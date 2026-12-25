// Media Clips: Quick clip.

import "./stills.js";   // load order
import {$app, ActPop, esc, known} from "./core.js";
import {Me, resPref} from "./account.js";
import {api, itemParams, langName, Settings, shortTime} from "./util.js";
import {clipLen, DOTS, endWithin, holdEdge, idxNextBtn, indexNext, lenHtml, lenTone, limitsOf, Motion, startWithin, tapFit, testLimits} from "./shared.js";
import {CC_IN_VIDEO, IMAGE_SUBS} from "./clip/tracks.js";
import {slideSeg} from "./ui.js";
import {STOP_REACH} from "./clip/range.js";
import {bandDraw, bandHalves, bandPieces, gridFl, gridGeo, gridKAt, gridRow} from "./clip/frames.js";
import {magnetOn, relPick, snapPoints, Step, stepTap} from "./clip/refine.js";

// Dialogue | Frames: the moment may have no dialogue (a fight, a song, a
// shot). Frames shows the last Q_SPAN s up to the pause point as a grid of
// preview thumbnails, Q_STEP s apart; a tap is that frame's Q_STEP s (as
// Find's). Dialogue by default; Frames when there's no dialogue before the
// pause (or no track). Full editor opens the frames' exact times in Refine
// (?range=).
// The Paused row and scrolling back: a red `● Paused at 3:04` row under the
// last line, as Find's stop row; a tap on it is a clip ending there (Find's
// End here rule). Near the list's top, 12 earlier lines come in above,
// what's on screen staying put.
const Quick = (() => {
  const LINES = 12, PAD_S = 0.2, PAD_E = 0.4, RAD = 10, INSET = 8, NEAR = 200;
  // Frames 5 s apart, as Find's (Plex's own thumbnail spacing, 2 s, would
  // mean more, smaller tiles).
  const Q_SPAN = 60, Q_STEP = 5, Q_LOADS = 6, Q_MORE = 60;
  let st = null;

  function show(sk) {
    const mine = st = {sk, d: null, lines: null, i: null, j: null, stage: 0, error: null, busy: false, drag: null,
                       mode: null, frames: null, fs: null, fe: null, fstage: 0, fok: false, fnone: false, ffail: 0};
    $app.innerHTML = `<div class="topnav"><a class="back" href="#/">‹ History</a></div>
      <div id="quick"><div class="msg">Loading${DOTS}</div></div>`;
    // From History's Now playing: the screen's frame at once, the header,
    // switch, lines area and buttons where they'll be, so the real screen
    // lands on it (as the Clip screen's loading frame) and no lone Loading
    // flashes at the top left between History and the screen.
    const np = known.get(`now:${sk}`);
    if (np) skeleton(mine, `Loading${DOTS}`, {title: np.title, label: np.label, poster: np.poster,
      range: np.state === "paused" ? {end: np.offset} : null, ended: false});
    document.getElementById("quick").addEventListener("click", e => {
      const b = e.target.closest("[data-qm]");
      if (b && st === mine) setMode(b.dataset.qm);
      const a = e.target.closest("[data-qreport], [data-qidx]");
      if (a && st === mine) noDlgAct(a);
    });
    load(mine);
    const onResize = () => { if (st === mine) { mine.vis = null; rowTimes(); paint(); } };
    window.addEventListener("resize", onResize);
    return () => { st = null; window.removeEventListener("resize", onResize); };
  }

  async function load(mine) {
    const lang = Settings.get("dlgLang") || "eng";
    try {
      const d = await api(`/api/now-playing/${encodeURIComponent(mine.sk)}?lang=${encodeURIComponent(lang)}`);
      if (st !== mine) return;
      mine.d = d;
      // HDR: the server's thumbnails aren't tone-mapped; Refine's lift.
      { const q = document.getElementById("quick"); if (q) q.classList.toggle("hdrthumb", !!d.hdr); }
      mine.len = clipLen(limitsOf(d.limits).max_clip_seconds);
      let dlg = d.subtitles && d.subtitles.dialogue;
      // An image-only file being read on open: its progress, as Find's, then
      // its lines; "No searchable dialogue" only once the read is done with
      // nothing.
      mine.ir = (d.subtitles && d.subtitles.image_read) || null;
      // Lines from a downloaded subtitle file while the file's own track is
      // read: they load as usual, with Find's warning above them.
      if (dlg != null && d.subtitles.image_read_sidecar && (mine.ir === "queued" || mine.ir === "reading")) {
        mine.side = {state: mine.ir};
        sidePoll(mine, lang);
      }
      if (dlg == null && (mine.ir === "queued" || mine.ir === "reading")) {
        render();
        for (let i = 0, fails = 0; i < 7200 && st === mine; i++) {
          let r;
          try { r = await api(`/api/image-read?${new URLSearchParams({lang, ...itemParams({session_key: mine.sk})})}`); }
          catch (e) {                      // a few failed asks in a row: say so (Find stops asking)
            if (++fails > 5) throw e;
            await new Promise(res => setTimeout(res, 6000));
            continue;
          }
          fails = 0;
          if (st !== mine) return;
          mine.ir = r.state;
          if (r.state === "ready") { dlg = r.analysis && r.analysis.dialogue; d.subtitles.analysis = r.analysis; break; }
          if (r.state !== "queued" && r.state !== "reading") break;
          mine.read = r;
          mine.waited = true;
          render();
          await new Promise(res => setTimeout(res, 2000));
        }
        mine.read = null;
      }
      if (dlg == null) { mine.lines = []; mine.none = true; return render(); }
      render();
      for (let i = 0; i < 300 && st === mine; i++) {
        const r = await fetch(`/api/sub-lines?${new URLSearchParams({sub_id: dlg, session_key: mine.sk, lang})}`,
          {credentials: "same-origin", headers: {"Accept": "application/json", "X-Media-Clips": "1"}});
        const body = await r.json().catch(() => ({}));
        if (st !== mine) return;
        if (!r.ok) throw new Error(body.error || `Server error ${r.status}`);
        if (r.status === 200) {
          const now = d.range ? d.range.end : d.duration;
          // Lines starting up to the pause: the Paused row goes under the last
          // (one starting just after the pause would sort above the row).
          const before = (body.lines || []).filter(l => l.s <= now);
          mine.lines = before.slice(-LINES);
          // The whole track (snap points), the lines up to the pause, and
          // where the shown ones start among them (scrolling back).
          mine.track = body.lines || [];
          mine.before = before;
          mine.off = before.length - mine.lines.length;
          // A track with no lines at all is no dialogue, not "none before the pause".
          mine.none = !mine.track.length;
          render();
          // Waited on a read and moved to Frames meanwhile: Find's three
          // pulses on Dialogue say the lines are in.
          if (mine.waited && mine.mode === "frames" && mine.lines.length) readyPulse();
          return;
        }
        mine.progress = body.progress || 0;
        if (mine.progress) mine.waited = true;
        mine.eta = body.eta;
        render();
        await new Promise(res => setTimeout(res, 1000));
      }
    } catch (e) {
      if (st !== mine) return;
      mine.error = e.message;
      render();
    }
  }

  // The file's own track being read while a downloaded file's lines show:
  // its progress under the warning; once in, the lines load again from it
  // when nothing is picked yet, else Full editor has them (a pick stays).
  async function sidePoll(mine, lang) {
    for (let i = 0, fails = 0; i < 7200 && st === mine && mine.side; i++) {
      await new Promise(res => setTimeout(res, 2000));
      if (st !== mine) return;
      let r;
      try { r = await api(`/api/image-read?${new URLSearchParams({lang, side: 1, ...itemParams({session_key: mine.sk})})}`); }
      catch (e) { if (++fails > 5) return; continue; }
      fails = 0;
      if (st !== mine) return;
      if (r.state === "queued" || r.state === "reading") { mine.side = r; sideNote(); continue; }
      const picked = mine.stage === 2 || mine.fstage === 2;
      mine.side = r.state === "ready" && picked ? {state: "ready"} : null;
      sideNote();
      if (r.state === "ready" && !picked) { mine.lines = null; load(mine); }
      return;
    }
  }
  function sideText(s) {
    const r = s.side;
    if (!r) return "";
    if (r.state === "ready") return "Built-in subtitles read. Full editor uses them.";
    const own = r.state === "queued" ? `Built-in subtitles queued${r.ahead ? ` · ${r.ahead} ahead` : ""}`
      : `Reading built-in subtitles${r.eta == null ? "" : r.eta < 60 ? " · under a minute" : ` · about ${Math.round(r.eta / 60)} min`}`;
    return `Lines from a downloaded subtitle file. May be out of sync.\n${own}`;
  }
  function sideNote() {
    const n = document.getElementById("qSide");
    if (!n || !st) return;
    const t = sideText(st);
    n.hidden = !t;
    n.textContent = t;
  }

  // One selection, two views (two ways of looking at the same clip, so a
  // switch never loses the pick). Every change in the view in use is copied
  // to the other at once, not on the switch. Lines → frames: the lines'
  // exact times. Frames → lines: the lines the clip overlaps, boxed, with
  // the frames' exact times kept (startT / endT); none (a silence): no box,
  // `No dialogue in clip`.
  function syncFromLines() {
    const s = st, r = range();
    if (!r) return;
    if (s.fs !== r.start || s.fe !== r.end) { s.fs = r.start; s.fe = r.end; s.fnotes = null; }
    s.fstage = 2;
  }
  function syncFromFrames() {
    const s = st;
    if (s.fs == null || !s.lines) return false;
    const grew = extendLines(s.fs);
    const L = s.lines, e = .05;
    let i = -1, j = -1;
    L.forEach((l, k) => { if (l.e > s.fs + e && l.s < s.fe - e) { if (i < 0) i = k; j = k; } });
    s.startT = s.fs; s.endT = s.fe; s.stage = 2;
    if (i < 0) { s.i = s.j = null; s.silent = true; } else { s.i = i; s.j = j; s.silent = false; }
    return grew;
  }
  // The shown lines reach back to t (data only: the list is drawn from
  // them on the next render). True when lines were added.
  function extendLines(t) {
    const s = st;
    let grew = false;
    while (s.off > 0 && s.lines.length && s.lines[0].s > t) {
      const n = Math.min(LINES, s.off);
      s.lines = s.before.slice(s.off - n, s.off).concat(s.lines);
      s.off -= n;
      if (s.i != null) { s.i += n; s.j += n; }
      grew = true;
    }
    return grew;
  }
  // A pick made in the lines: the frames' exact times no longer apply.
  const linesOwn = () => { st.startT = null; st.silent = false; };

  function range() {
    const s = st, L = s.lines;
    if (s.mode === "frames") {
      if (s.fs == null) return null;
      return {start: s.fs, end: s.fe, frames: true};
    }
    if (s.i == null) return s.silent && s.startT != null ? {i: null, j: null, start: s.startT, end: s.endT, stop: true, silent: true} : null;
    // Index L.length is the Paused row: End on the stop spot (stopT). After
    // a tap on that row End is where it snapped (endT), which may be short
    // of the row (before the line paused in), the box ending on the line before.
    const K = L.length, end = s.endT != null ? s.endT : s.j < K ? lineEnd(L[s.j]) : stopT();
    let start = s.startT != null ? s.startT : s.i < K ? lineStart(L[s.i]) : Math.max(0, end - s.len);
    if (start > end - .1) start = Math.max(0, end - s.len);
    return {i: s.i, j: s.j, start, end, stop: s.j === K || s.endT != null || s.startT != null};
  }
  // A line's padded edges, in tenths (shared by range() and the one-tap cap,
  // so the cap is checked on what's exported).
  const lineStart = l => Math.max(0, Math.floor((l.s - PAD_S) * 10) / 10);
  const lineEnd = l => Math.min(st.d.duration, Math.ceil((l.e + PAD_E) * 10) / 10);
  // This account's length limits (shared.js's rules, as the Clip screen), so
  // a range can't grow past the max with only Export to say so.
  const lim = () => { const L = limitsOf(st.d.limits); return {max: Number(L.max_clip_seconds) || 0, conf: Number(L.confirm_above_seconds) || 0}; };
  // The lines box held to the max with `which` the edge that moved: that
  // edge exactly at the max (a tenth inside), as the Clip screen's drag
  // stop, the box on the line holding it. True when the max held it.
  function holdLines(which) {
    const s = st, r = range(), {max} = lim();
    if (!r || r.silent || !max || r.end - r.start < max - 1e-6) return false;
    const L = s.lines, K = L.length;
    if (which === "end") {
      const e = endWithin(r.start, max);
      let j = s.i;
      while (j + 1 < K && j + 1 <= s.j && L[j + 1].s < e - 1e-6) j++;
      s.j = j; s.endT = e;
    } else {
      const a = startWithin(r.end, max);
      let i = Math.min(s.j, K - 1);
      while (i - 1 >= s.i && i - 1 >= 0 && L[i - 1].e > a + 1e-6) i--;
      s.i = i; s.startT = a;
    }
    return true;
  }
  // The pause point, and where a clip ending there ends: Find's End here
  // (range.js → stopEnd): the stop to the tenth, then the nearest line's
  // start or end, or a shot cut, within STOP_REACH either side.
  const pauseT = () => (st.d && st.d.range ? st.d.range.end : null);
  function stopT() {
    const s = st, P = pauseT(), v = Math.min(s.d.duration, Math.max(1, Math.round(P * 10) / 10));
    const p = relPick(snapPoints("end", s.cuts, s.fr || 24, s.track), "end", v, STOP_REACH);
    return p ? p.t : v;
  }
  // Shot cuts around a time (GET /api/cuts, as Find asks for them); true
  // once new ones are in.
  function cutsNear(t) {
    const s = st, a = Math.max(0, t - 15), b = Math.min(s.d.duration, t + 15);
    if ((s.cutSpans || []).some(([x, y]) => x <= a + .5 && y >= b - .5)) return Promise.resolve(false);
    const q = new URLSearchParams({start: a.toFixed(1), end: b.toFixed(1), session_key: s.sk});
    return api(`/api/cuts?${q}`).then(j => {
      if (st !== s) return false;
      const all = [...(s.cuts || []), ...(j.cuts || []).map(c => (Array.isArray(c) ? c : [c, c]))].sort((x, y) => x[0] - y[0]);
      s.cuts = all.filter((c, i) => !i || c[0] - all[i - 1][0] > .005);
      if (j.fps) s.fr = j.fps;
      (s.cutSpans || (s.cutSpans = [])).push([a, Math.max(a, j.end)]);
      return true;
    }).catch(() => false);
  }

  // Under the switch, a thin bar while the subtitles are read (on Frames
  // nothing else says the read is still going). Its room is always there
  // (hidden, not gone), so nothing moves when it comes and goes.
  const readFrac = s => s.lines != null ? null : s.read && s.read.state === "reading" ? s.read.progress || 0
    : s.read && s.read.state === "queued" ? 0 : s.progress ? s.progress : null;
  const BAR = s => { const f = readFrac(s);
    return `<div class="qread" id="qRead"${f == null ? " data-off" : ""} aria-hidden="true"><i style="width:${(100 * (f || 0)).toFixed(1)}%"></i></div>`; };
  function readBar() {
    const s = st, b = document.getElementById("qRead");
    if (!s || !b) return;
    const f = readFrac(s);
    b.toggleAttribute("data-off", f == null);
    if (f != null) b.firstChild.style.width = `${(100 * f).toFixed(1)}%`;
  }
  const SEG = s => `<div class="qseg"><div class="qsegw"><div class="modeseg" role="radiogroup" aria-label="Pick from"><span class="seg-ind" aria-hidden="true"></span>
      <button type="button" role="radio" data-qm="dialogue" aria-checked="${s.mode !== "frames"}">Dialogue</button>
      <button type="button" role="radio" data-qm="frames" aria-checked="${s.mode === "frames"}"${s.fnone || !s.d || s.d.part_id == null ? ' aria-disabled="true"' : ""}>Frames</button></div>${BAR(s)}</div></div>`;
  // The whole switch pulses (its ring isn't clipped, as a half's would be),
  // Dialogue's half flashing.
  function readyPulse() {
    const b = document.querySelector("#quick .qseg .modeseg");
    if (!b) return;
    b.classList.remove("pulse");
    void b.offsetWidth;
    b.classList.add("pulse");
  }
  function setMode(m) {
    const s = st;
    if (m === "dialogue") { const b = document.querySelector("#quick .qseg .modeseg"); if (b) b.classList.remove("pulse"); }
    if (!s || !s.d || m === (s.mode || "dialogue")) return;
    if (m === "frames" && (s.fnone || s.d.part_id == null)) {
      const h = document.querySelector("#quick .qhint");
      if (h) setHint(h, "No preview thumbnails for this file");
      return;
    }
    // The switch slides like the editor's: the screen is redrawn, so the
    // highlight and the labels' colours start from where they were.
    const old = document.querySelector("#quick .qseg .modeseg"), ind = old && old.querySelector(".seg-ind");
    const from = ind && old.classList.contains("ind") ? ind.getBoundingClientRect() : null;
    const cols = old ? [...old.querySelectorAll("button")].map(b => getComputedStyle(b).color) : null;
    // Find ⇄ Refine's shared-axis move (lines.js → slideModes): the leaving
    // view fades out 30 px toward the side it goes, the new one fades in
    // from 30 px on the other side. Dialogue is on the left. The screen is
    // redrawn, so what leaves is a copy where it was.
    const dir = m === "dialogue" ? -1 : 1, SHIFT = 30, ghosts = [];
    if (!Motion.reduced()) for (const n of document.querySelectorAll("#quick > .qhint:not(.gone), #quick > .qscroll")) {
      const r = n.getBoundingClientRect(), cs = getComputedStyle(n), g = n.cloneNode(true);
      g.removeAttribute("id");
      g.querySelectorAll("[id]").forEach(x => x.removeAttribute("id"));
      Object.assign(g.style, {position: "fixed", left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px`,
        margin: "0", zIndex: "30", pointerEvents: "none", maskImage: cs.maskImage, webkitMaskImage: cs.webkitMaskImage});
      ghosts.push([g, n.scrollTop]);
    }
    s.mode = m;
    if (s.opt != null || s.fopt != null) { s.opt = s.fopt = null; ActPop.hide(); }
    s.vis = null; s.tw = null;
    render();
    for (const [g, top] of ghosts) {
      document.body.appendChild(g);
      g.scrollTop = top;
      g.animate([{opacity: 1, transform: "none"}, {opacity: 0, transform: `translateX(${-dir * SHIFT}px)`}],
                {duration: Motion.ms("quick"), easing: Motion.EASE, fill: "forwards"}).finished.then(() => g.remove(), () => g.remove());
    }
    if (ghosts.length) {
      const main = $app.closest("main") || $app;
      main.classList.add("mslide");                   // no sideways scrollbar from the 30 px
      const ins = [...document.querySelectorAll("#quick > .qhint:not(.gone), #quick > .qscroll")].map(n =>
        n.animate([{opacity: 0, transform: `translateX(${dir * SHIFT}px)`}, {opacity: 1, transform: "none"}],
                  {duration: Motion.ms("move"), easing: Motion.EASE, fill: "backwards"}));
      Promise.all(ins.map(a => a.finished.catch(() => {}))).then(() => main.classList.remove("mslide"));
    }
    const seg = document.querySelector("#quick .qseg .modeseg");
    if (!seg) return;
    const D = Motion.ms("move");
    slideSeg(seg, '[aria-checked="true"]', D, from);
    if (cols && !Motion.reduced()) [...seg.querySelectorAll("button")].forEach((b, k) => {
      const to = getComputedStyle(b).color;
      if (cols[k] && cols[k] !== to) b.animate([{color: cols[k]}, {color: to}], {duration: D * .6, easing: Motion.EASE});
    });
  }
  // Every draw of the switch: the highlight under the picked button, no slide.
  const segPlace = box => { const g = box.querySelector(".qseg .modeseg"); if (g) slideSeg(g, '[aria-checked="true"]'); };
  const headOf = (src, title, label, when) => `<div class="head"><img class="poster lg" src="${esc(src)}" alt="">
        <div class="meta"><div class="t">${esc(title)}</div><div class="l">${esc(label)}</div>
        <div class="w">${esc(when)}</div></div></div>`;
  // The screen's frame before the lines are in: the header, an empty lines
  // area with a note and the buttons, Export waiting for the lines.
  function skeleton(s, note = `Loading${DOTS}`, d = s.d) {
    const box = document.getElementById("quick");
    if (!box || !d) return;
    const head = headOf(d.poster, d.title, d.label, d.range ? `Paused at ${shortTime(d.range.end)}` : d.ended ? "Playback ended" : "Now playing");
    // While the lines load, the hint they'll open with (it doesn't pop in
    // after); blank while a read runs (minutes for image subtitles: there's
    // nothing to tap yet). Its space stays.
    const hint = s.lines == null && !s.read && !s.progress ? "Tap the first line" : "";
    box.innerHTML = `${head}${SEG(s)}<p class="qhint">${hint}</p><div class="qscroll qwaitbox"><div class="msg qwait">${note}</div></div>
      <div class="qbar"><div class="qsum"></div><button class="btn primary" type="button" disabled>Export / Share</button>
        <a class="btn" href="#/clip/now/${encodeURIComponent(s.sk)}">Full editor</a></div>`;
    segPlace(box);
    box.classList.add("qready");
    fitTop(box);
  }
  function fitTop(box) {
    // The room above the box. Nothing goes below it: the page's bottom
    // padding is off while Quick clip fills the window (app.css; on an
    // iPhone it would be dead space under Full editor).
    box.style.setProperty("--qtop", `${Math.ceil(box.getBoundingClientRect().top + scrollY)}px`);   // up: never a hair over the window (a 1 px page scroll)
  }

  // The whole screen; after this, picks and drags only repaint the box, the
  // tabs, the hint and the bar (paint), so a drag never loses its rows.
  function render() {
    const s = st, box = document.getElementById("quick");
    if (!box || !s) return;
    const d = s.d;
    const head = d ? `<div class="head"><img class="poster lg" src="${esc(d.poster)}" alt="">
        <div class="meta"><div class="t">${esc(d.title)}</div><div class="l">${esc(d.label)}</div>
        <div class="w">${d.range ? `Paused at ${shortTime(d.range.end)}` : d.ended ? "Playback ended" : "Now playing"}</div></div></div>` : "";
    if (s.error) { box.classList.remove("qready"); box.innerHTML = `${head}<div class="msg err">${esc(s.error)}</div>`; return; }
    if (!d) { box.innerHTML = `<div class="msg">Loading${DOTS}</div>`; return; }
    readBar();
    // Dialogue unless there's none before the pause.
    if (s.mode == null && s.lines != null) s.mode = !s.lines.length && d.part_id != null && !s.fnone ? "frames" : "dialogue";
    // Built once per switch: the subtitle read's progress and the lines
    // arriving re-render Dialogue, never the frames (scroll and loads kept).
    if (s.mode === "frames") { if (!document.getElementById("qFrames")) renderFrames(head); return; }
    const full = `#/clip/now/${encodeURIComponent(s.sk)}`;
    // No lines yet, or none at all: the frame stays (header, lines area,
    // Export / Share greyed, Full editor at the bottom) and only its note
    // changes (otherwise, with no dialogue, the button jumps up under the
    // note and Export is gone).
    if (s.lines == null || !s.lines.length) {
      // Loading until the read reports progress (lines already read answer at
      // once, and "Reading subtitles" would flash in between).
      const note = s.lines == null ? readNote(s)
        : s.none ? noDlgHtml(s)
        : `No dialogue before ${d.range ? shortTime(d.range.end) : "here"}. Use the full editor.`;
      const w = box.querySelector(".qwait");
      const was = n => (box.querySelector(n) || {}).textContent;
      const when = d.range ? `Paused at ${shortTime(d.range.end)}` : d.ended ? "Playback ended" : "Now playing";
      if (w && was(".head .t") === d.title && was(".head .w") === when) {
        w.innerHTML = note;
        // The frame was first drawn from the Now playing row, before the
        // title's details (no part yet, so Frames greyed); without this it
        // stays greyed through a read while Frames works.
        const fb = box.querySelector('.qseg [data-qm="frames"]');
        if (fb) fb.setAttribute("aria-disabled", String(!!(s.fnone || d.part_id == null)));
        const h = box.querySelector(".qhint");
        if (h && (s.read || s.progress || s.lines != null)) h.textContent = "";   // a read under way: nothing to tap yet
      } else skeleton(s, note);
      return;
    }
    const P = pauseT();
    box.innerHTML = `${head}${SEG(s)}<p class="qside" id="qSide" role="status"${sideText(s) ? "" : " hidden"}>${esc(sideText(s))}</p><p class="qhint" id="qHint" aria-live="polite"></p>
      <div class="qscroll" id="qScroll"><div class="qwrap" id="qWrap">${s.off ? MORE("lines") : ""}
        <ol class="qlines" id="qList">${lineRows(s.lines, 0)}${P != null ? `<li class="stop" tabindex="0" data-k="${s.lines.length}"><span class="mkline"><i class="exact"></i>Paused at ${shortTime(P)}</span></li>` : ""}</ol>
        <svg class="dbox" id="qBox" aria-hidden="true"></svg>
        <div class="rtab" id="qTabS" data-which="start" tabindex="0" role="slider" aria-label="Start" hidden>Start</div>
        <div class="rtab" id="qTabE" data-which="end" tabindex="0" role="slider" aria-label="End" hidden>End</div>
      </div></div>
      <div class="qbar"><div class="qsum" id="qSum"></div>
        <button class="btn primary" id="qWatch" type="button">Export / Share</button>
        <a class="btn" id="qFull" href="${full}">Full editor</a>
        <p class="note err" id="qErr"></p></div>`;
    segPlace(box);
    box.classList.add("qready");
    scrollTo({top: 0});
    fitTop(box);
    // One listener for the list, so lines added above later need none of their own.
    const list = document.getElementById("qList");
    const pick = li => (li.classList.contains("stop") ? stopTap() : tap(+li.dataset.k));
    list.addEventListener("click", e => { const li = e.target.closest("li[data-k]"); if (li) pick(li); });
    list.addEventListener("keydown", e => {
      if (e.target.matches("li[data-k]") && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); pick(e.target); }
    });
    for (const id of ["qTabS", "qTabE"]) wireTab(document.getElementById(id));
    document.getElementById("qWatch").addEventListener("click", () => watch(false));
    paint();
    requestAnimationFrame(paint);                    // again once fonts and layout have settled
    // Opens at the bottom (the last lines and the Paused row); back from
    // Frames with lines picked, on the first of them.
    const sc = document.getElementById("qScroll");
    const first = s.i != null && list.querySelector(`li[data-k="${s.i}"]`);
    sc.scrollTop = first ? first.offsetTop - sc.clientHeight / 3 : sc.scrollHeight;
    sc.addEventListener("scroll", () => nearTop(), {passive: true});
    nearTop();
  }
  // While the subtitles are read: Find's wording. A text read reports its
  // progress through /api/sub-lines, an image-only file's through
  // /api/image-read.
  const left = eta => eta == null ? "" : eta < 15 ? " · a few seconds"
    : eta < 60 ? ` · about ${Math.min(50, Math.round(eta / 10) * 10)} s` : ` · about ${Math.round(eta / 60)} min`;
  function readNote(s) {
    const r = s.read;
    if (r && r.state === "queued") return `Dialogue queued${r.ahead ? ` · ${r.ahead} ahead` : ""}${DOTS}`;
    if (r && r.state === "reading") return `Reading subtitles · ${Math.round((r.progress || 0) * 100)}%${left(r.eta)}`;
    if (s.progress) return `Reading subtitles · ${Math.round(s.progress * 100)}%${left(s.eta)}`;
    return `Loading${DOTS}`;
  }
  // Nothing readable: Find's greyed bubble, in place of the lines.
  // The cause from the file's tracks; Report missing dialogue; the owner's
  // Index next.
  function qCause(s) {
    const sub = s.d.subtitles || {}, tr = sub.tracks || [], srv = (Me.user && Me.user.server) || "the server";
    if (!tr.length) return [`No subtitles on ${srv}.`];
    const text = tr.filter(t => !IMAGE_SUBS.has(t.codec) && !CC_IN_VIDEO.has(t.codec));
    if (!text.length && tr.some(t => IMAGE_SUBS.has(t.codec)))
      return s.ir === "off" ? ["Image subtitles only.", "Reading them is off on this server."] : ["Image subtitles couldn't be read."];
    if (!text.length) return ["Captions inside the video can't be searched."];   // only EIA-608/708 left
    return [`No ${langName(sub.dialogue_lang || Settings.get("dlgLang") || "eng")} subtitles.`];
  }
  function noDlgHtml(s) {
    const asked = !!s.d.subs_requested;
    return `<div class="qnodlg"><span class="why"><b>No searchable dialogue</b>${qCause(s).map(c => `<span class="cause">${esc(c)}</span>`).join("")}</span>
      <span class="acts"><button class="btn sm" type="button" data-qreport${asked ? " disabled" : ""}>${asked ? "Reported" : "Report missing dialogue"}</button>${
      idxNextBtn(s.d.rating_key, "data-qidx")}</span>
      <span class="note err" id="qNoErr" role="alert"></span></div>`;
  }
  async function noDlgAct(b) {
    const s = st, err = document.getElementById("qNoErr");
    if (!s || !s.d || b.disabled) return;
    b.disabled = true;
    try {
      if (b.hasAttribute("data-qidx")) { b.textContent = await indexNext(s.d.rating_key)[0].run(); }
      else {
        await api("/api/index/report", {method: "POST", body: JSON.stringify({
          rating_key: String(s.d.rating_key), reason: "missing_subs", stream_id: null,
          language: (s.d.subtitles && s.d.subtitles.dialogue_lang) || null, at_ms: null})});
        s.d.subs_requested = true;
        b.textContent = "Reported";
      }
      if (err) err.textContent = "";
    } catch (e) {
      b.disabled = false;
      if (err) err.textContent = e.message;
    }
  }
  const lineRows = (L, k0) => L.map((l, k) => `<li tabindex="0" data-k="${k0 + k}"><time>${shortTime(l.s)}</time><div class="lt"><span>${
    esc(l.t).replace(/\n/g, "<br>")}</span></div></li>`).join("");
  const MORE = what => `<div class="qmore" id="qMore">Loading earlier ${what}${DOTS}</div>`;

  // Scrolling back: near the list's top, the LINES lines before the first
  // shown come in above it (from the track already read), and the list
  // moves by what was added, so the rows on screen stay where they were.
  // Not during a drag (the dragged edge is measured in the list). Again
  // while still near the top, down to the item's start.
  function nearTop() {
    const s = st;
    if (!s || s.moreRaf) return;
    s.moreRaf = requestAnimationFrame(() => {
      s.moreRaf = 0;
      const sc = document.getElementById("qScroll");
      if (st !== s || !sc || s.drag || s.fdrag || sc.scrollTop > NEAR) return;
      if (s.mode === "frames" ? moreFrames() : moreLines()) nearTop();
    });
  }
  // Keeps what's on screen where it is while `change` adds rows above it.
  function keepView(change) {
    const sc = document.getElementById("qScroll"), top = sc.getBoundingClientRect().top;
    const a = [...sc.querySelectorAll("li")].find(li => li.getBoundingClientRect().bottom > top) || null;
    const y0 = a && a.getBoundingClientRect().top;
    change();
    if (a) sc.scrollTop += a.getBoundingClientRect().top - y0;
  }
  function moreLines() {
    const s = st, list = document.getElementById("qList");
    if (!list || !s.off) return false;
    const n = Math.min(LINES, s.off), add = s.before.slice(s.off - n, s.off);
    if (s.opt != null) setOpt(null);
    keepView(() => {
      s.off -= n;
      s.lines = add.concat(s.lines);
      if (s.i != null) { s.i += n; s.j += n; }
      list.querySelectorAll("li[data-k]").forEach(li => { li.dataset.k = +li.dataset.k + n; });
      list.insertAdjacentHTML("afterbegin", lineRows(add, 0));
      if (!s.off) document.getElementById("qMore").remove();
    });
    s.vis = null; s.tw = null;                       // the box moved with its lines: drawn there, no glide
    paint();
    return true;
  }
  // The Paused row (Find's stop row): a clip ending at the stop spot, Start
  // at the first line in the 10 s before it (none: 10 s before End). Cuts near the stop come after: if one is nearer
  // and the clip still ends there, End moves to it.
  function stopTap() {
    const s = st;
    stopPick();
    s.stage = 2;
    setOpt(null);
    paint();
    // Only while the pick is still the Paused row's (or a Start moved
    // meanwhile would be put back).
    const was = [s.i, s.j, s.endT];
    cutsNear(pauseT()).then(got => {
      if (!got || st !== s || s.i !== was[0] || s.j !== was[1] || s.endT !== was[2]) return;
      stopPick();
      if (s.mode !== "frames") paint();
      else { syncFromLines(); paint(); }
    });
  }
  // The rows that End at the stop spot covers: the Paused row when End is
  // on or past it, else the last line starting before End.
  function stopPick() {
    const s = st, K = s.lines.length, end = stopT();
    const i = s.lines.findIndex(l => l.s >= end - s.len - 1e-6);
    let j = end >= pauseT() - .05 ? K : s.lines.reduce((a, l, k) => (l.s < end - 1e-6 ? k : a), -1);
    s.i = i < 0 ? K : i;
    if (j < s.i) j = K;
    s.j = j; s.endT = end;
    linesOwn();
  }

  // The first tap picks just the line tapped (as Find's first tap). After
  // that a tap opens Start here / End here, as in Dialogue mode; the tabs
  // adjust.
  function tap(k) {
    const s = st;
    if (s.stage === 2 && !s.silent) { setOpt(s.opt === k ? null : k); return; }
    s.i = k; s.j = k; s.stage = 2;
    s.endT = null; linesOwn();
    // One line longer than the max on its own: cut at the max (otherwise the
    // export would be refused).
    const max = limitsOf(s.d.limits).max_clip_seconds, a = lineStart(s.lines[k]);
    if (max > 0 && s.j === k && lineEnd(s.lines[k]) - a > max + 1e-6) s.endT = Math.floor((a + max) * 10) / 10;
    paint();
  }
  function act(k, what) {
    const s = st, r0 = range();
    if (what === "start") { s.i = Math.min(k, s.j); s.startT = null; }
    else if (what === "end") { s.j = Math.max(k, s.i); s.endT = null; }
    // Past a limit the other end comes in (shared.js → tapFit, as Find):
    // onto the last whole line inside it, else mid-line a tenth inside.
    const r = range(), L = s.lines, K = L.length;
    if (r && r0) {
      let idx = null;
      const fit = (t, isEnd) => {
        if (isEnd) { let j = Math.min(s.j, K - 1); while (j > s.i && lineEnd(L[j]) > t + 1e-6) j--; if (lineEnd(L[j]) <= t + 1e-6) { idx = j; return lineEnd(L[j]); } }
        else { let i = s.i; while (i < s.j && i < K && lineStart(L[i]) < t - 1e-6) i++; if (i < K && lineStart(L[i]) >= t - 1e-6) { idx = i; return lineStart(L[i]); } }
        idx = null;
        return isEnd ? endWithin(r.start, t - r.start) : startWithin(r.end, r.end - t);
      };
      const f = tapFit(what, r.start, r.end, lim(), r0.end - r0.start, s.limAt === `${r0.start}-${r0.end}`, fit);
      if (f.tone) {
        if (what === "start") { if (idx != null) { s.j = idx; s.endT = null; } else { s.j = s.i; s.endT = f.end; } }
        else if (idx != null) { s.i = idx; s.startT = null; } else { s.i = s.j; s.startT = f.start; }
        s.limAt = `${f.start}-${f.end}`;
      }
    }
    setOpt(null);
    paint();
  }
  // Start here / End here in the action bubble (opening them under the line
  // would move the rows): pointed at the line tapped, only the ones that
  // make a clip.
  function setOpt(k) {
    const s = st, rows = [...document.querySelectorAll("#qList li[data-k]")];
    s.opt = k;
    if (k == null || !rows[k]) { ActPop.hide(); return; }
    const acts = [];
    if (k <= s.j) acts.push(["start", "Start here"]);
    if (k >= s.i) acts.push(["end", "End here"]);
    ActPop.show(rows[k], acts, {
      scroller: document.getElementById("qScroll"),
      onAct: a => { if (st === s) { s.opt = null; act(k, a); } },
      onDismiss: () => { if (st === s && s.opt === k) s.opt = null; },
    });
  }

  // Frames: the last Q_SPAN s up to the pause point, one every Q_STEP s, the
  // time once per row (rowTimes). Built once per switch; picks and drags
  // only repaint (paintFrames).
  // Find's selection: the clip is one orange outline running row to row over
  // its frames, with Find's Start / End tabs on its ends (frames.js's band,
  // shared), not a border per frame. The first tap is that frame (Q_STEP s),
  // then a tap opens Start here / End here.
  // A tab drags as Find's does (the frame under the finger is the edge
  // frame, the outline's end under the finger, the grid scrolling near its
  // edges) and on release snaps to a cut or line edge within 2 s with the
  // magnet on, a frame split by it dashed from its middle out and the tab
  // saying why (`End · Cut`). A quick tap on a tab: the step arrows. A red
  // line across the frame holding the pause. Near the top, Q_MORE s more.
  function renderFrames(head) {
    const s = st, d = s.d, box = document.getElementById("quick");
    if (!s.frames) {
      const P = pauseT() != null ? pauseT() : d.duration, a = Math.max(0, P - Q_SPAN);
      s.frames = [];
      for (let t = Math.ceil(a / Q_STEP) * Q_STEP; t <= Math.min(P, d.duration - 1); t += Q_STEP) s.frames.push(t);
      if (!s.frames.length) s.frames.push(Math.floor(Math.max(0, Math.min(P, d.duration - 1)) / Q_STEP) * Q_STEP);
      s.fblank = 0;
    }
    const full = `#/clip/now/${encodeURIComponent(s.sk)}`;
    box.innerHTML = `${head}${SEG(s)}<p class="qhint" id="qHint" aria-live="polite"></p>
      <div class="qscroll" id="qScroll"><div class="qfwrap" id="qFWrap">${s.frames[0] > 0 ? MORE("frames") : ""}
        <ol class="qframes" id="qFrames">${BLANKS(s.fblank)}${tiles(s.frames)}</ol>
        <div class="dfsel" id="qFSel" aria-hidden="true"></div>
        <div class="rtab" id="qFTabS" data-which="start" tabindex="0" role="slider" aria-label="Start" hidden>Start</div>
        <div class="rtab" id="qFTabE" data-which="end" tabindex="0" role="slider" aria-label="End" hidden>End</div>
      </div></div>
      <div class="qbar"><div class="qsum" id="qSum"></div>
        <button class="btn primary" id="qWatch" type="button">Export / Share</button>
        <a class="btn" id="qFull" href="${full}">Full editor</a>
        <p class="note err" id="qErr"></p></div>`;
    segPlace(box);
    box.classList.add("qready");
    scrollTo({top: 0});
    fitTop(box);
    s.fbv = null; s.fbTw = null;
    document.getElementById("qFrames").addEventListener("click", e => {
      const li = e.target.closest("li[data-t]");
      if (li) ftap(li);
    });
    for (const id of ["qFTabS", "qFTabE"]) fWire(document.getElementById(id));
    document.getElementById("qWatch").addEventListener("click", () => watch(false));
    rowTimes();
    paint();
    // Opens at the pause point (the last frame), as the lines open at the bottom.
    // Back from Dialogue with frames picked: the first of them in view.
    const sc = document.getElementById("qScroll");
    const place = () => {
      const li = s.fs != null && fTile(s.fs);
      sc.scrollTop = li ? li.offsetTop - sc.clientHeight / 3 : sc.scrollHeight;
    };
    place();
    requestAnimationFrame(() => { if (sc.isConnected) { place(); paint(); nearTop(); } });
    sc.addEventListener("scroll", () => nearTop(), {passive: true});
    s.fq = [...document.querySelectorAll("#qFrames li[data-t]")].reverse();
    loadFrames(s);
    // A selection made in the lines further back than the frames go: more
    // frames above until it's in, then it's in view.
    let more = false;
    while (s.fs != null && s.frames[0] > s.fs + 1e-6 && moreFrames()) more = true;
    if (more) place();
  }
  const BLANKS = n => '<li class="qblank" aria-hidden="true"></li>'.repeat(n);
  // A frame's tile, its stop line when the pause point is in its Q_STEP s.
  function tiles(ts) {
    const s = st, P = pauseT(), last = s.frames[s.frames.length - 1];
    const mk = t => P != null && P >= t && (P < t + Q_STEP || t === last)
      ? `<i class="fmk" style="left:${Math.max(2, 100 * Math.min(1, (P - t) / Q_STEP)).toFixed(1)}%" aria-hidden="true"></i>` : "";   // not clipped away at the frame's very start
    return ts.map(t => `<li data-t="${t}"><button type="button" aria-label="${shortTime(t)}"><span class="frs-img"><img alt="" hidden>${mk(t)}</span><time>${shortTime(t)}</time></button></li>`).join("");
  }
  const fCols = ol => getComputedStyle(ol).gridTemplateColumns.split(" ").filter(Boolean).length || 3;
  // The time in the left gutter, once per row (Find's layout; a time under
  // every tile would make them smaller and add little).
  function rowTimes() {
    const ol = document.getElementById("qFrames");
    if (!ol) return;
    const cols = fCols(ol);
    [...ol.children].forEach((li, k) => li.classList.toggle("rowstart", k % cols === 0));
  }
  // A time's tile (and its index among the grid's children: blanks first).
  const fIdx = t => st.fblank + Math.max(0, Math.min(st.frames.length - 1, Math.floor((t - st.frames[0]) / Q_STEP + 1e-6)));
  const fTile = t => document.getElementById("qFrames").children[fIdx(t)];
  // Thumbnails, nearest the middle of the view first (at first the pause
  // point; after a fling up, what it landed on), a few at a time. Nothing
  // loads at all: the file has no preview thumbnails, and Dialogue comes back.
  function loadFrames(s) {
    const mine = document.getElementById("qFrames"), sc = document.getElementById("qScroll");
    let busy = 0;                                  // this grid's loads (a rebuilt grid starts its own)
    const next = () => {
      const r = sc.getBoundingClientRect(), mid = r.top + r.height / 2;
      let bk = -1, bd = Infinity;
      s.fq.forEach((li, k) => { const b = li.getBoundingClientRect(), d = Math.abs(b.top + b.height / 2 - mid); if (d < bd) { bd = d; bk = k; } });
      return s.fq.splice(bk, 1)[0];
    };
    const pump = () => {
      while (busy < Q_LOADS && s.fq.length) {
        const li = next(), img = li.querySelector("img");
        if (!li.isConnected) continue;
        busy++;
        img.onload = () => { busy--; s.fok = true; img.hidden = false; li.classList.add("on"); if (st === s && mine.isConnected) pump(); };
        img.onerror = () => {
          busy--;
          if (st !== s || !mine.isConnected) return;
          if (!s.fok && ++s.ffail >= 3) { s.fnone = true; s.mode = "dialogue"; render(); return; }
          li.classList.add("miss");
          pump();
        };
        img.src = `/api/thumb/${s.d.part_id}/${li.dataset.t}`;
      }
    };
    s.fpump = pump;
    pump();
  }
  // Q_MORE s more above (a whole number of rows, so no frame changes
  // column), down to the item's start: there, blank cells first so the
  // columns still hold. The view kept as for the lines.
  function moreFrames() {
    const s = st, ol = document.getElementById("qFrames");
    if (!ol || !s.frames || s.frames[0] <= 0) return false;
    const cols = fCols(ol), have = Math.round(s.frames[0] / Q_STEP);
    let n = cols * Math.ceil(Q_MORE / Q_STEP / cols), b = 0;
    if (n >= have) { n = have; b = (cols - n % cols) % cols; }
    const add = [];
    for (let k = n; k >= 1; k--) add.push(s.frames[0] - k * Q_STEP);
    if (s.fopt) { s.fopt = null; ActPop.hide(); }
    keepView(() => {
      s.frames = add.concat(s.frames);
      s.fblank = b;
      ol.insertAdjacentHTML("afterbegin", BLANKS(b) + tiles(add));
      if (s.frames[0] <= 0) document.getElementById("qMore").remove();
      rowTimes();
    });
    s.fbv = null; s.fbTw = null;                   // the band moved with its frames: drawn there, no glide
    s.fq.push(...[...ol.querySelectorAll("li[data-t]")].slice(0, n));
    if (s.fpump) s.fpump();
    paintFrames();
    return true;
  }
  function ftap(li) {
    const s = st, t = +li.dataset.t, end = Math.min(s.d.duration, t + Q_STEP);
    s.flast = null;                                  // the step arrows go
    if (s.fstage === 2) { fOpt(s.fopt === t ? null : t); return; }
    // The first tap (as Find's frames): this frame's 5 s, within the max
    // length.
    const max = limitsOf(s.d.limits).max_clip_seconds;
    s.fs = t; s.fe = max > 0 ? Math.min(end, t + max) : end; s.fstage = 2;
    s.fnotes = null;
    paint();
  }
  // Start here / End here over a frame (as Find's frames): Start on the
  // frame (End pulled out a frame if it was before), End after its Q_STEP s.
  function fOpt(t) {
    const s = st;
    s.fopt = t;
    if (t == null) { ActPop.hide(); return; }
    ActPop.show(fTile(t).querySelector("button"), [["start", "Start here"], ["end", "End here"]], {
      scroller: document.getElementById("qScroll"),
      onAct: a => {
        if (st !== s) return;
        s.fopt = null;
        const end = Math.min(s.d.duration, t + Q_STEP), was = [s.fs, s.fe];
        if (a === "start") { s.fs = t; if (s.fe <= t + .1) s.fe = end; }
        else { s.fe = end; if (s.fs >= end - .1) s.fs = t; }
        // Past a limit the other end comes in (shared.js → tapFit, as Find's frames).
        const f = tapFit(a, s.fs, s.fe, lim(), was[1] - was[0], s.flimAt === `${was[0]}-${was[1]}`);
        if (f.tone) { s.fs = f.start; s.fe = f.end; s.flimAt = `${f.start}-${f.end}`; }
        s.fnotes = null;
        paint();
      },
      onDismiss: () => { if (st === s && s.fopt === t) s.fopt = null; },
    });
  }
  function paintFrames() {
    const s = st, hint = document.getElementById("qHint"), ol = document.getElementById("qFrames");
    if (!hint || !ol) return;
    setHint(hint, s.fstage === 0 ? "Tap the first frame" : "");
    const lis = ol.children;
    for (const li of lis) {
      if (!li.dataset.t) continue;
      const t = +li.dataset.t, on = s.fs != null && t + Q_STEP > s.fs && t < s.fe;
      if (li.classList.contains("in") !== on) li.classList.toggle("in", on);
    }
    fBand();
    paintBar();
  }
  // Where an edge is inside its frame (a snap or a step): that frame split.
  const fMid = t => Math.abs((t - st.frames[0]) / Q_STEP - Math.round((t - st.frames[0]) / Q_STEP)) > 1e-6;
  const fSplit = which => which === "end" ? fMid(st.fe) && st.fe < st.d.duration - 1e-3 : fMid(st.fs);
  // The band in flow coordinates, gliding to a change (as Find's fBand).
  function fBand() {
    const s = st, ol = document.getElementById("qFrames"), L = document.getElementById("qFSel");
    const tS = document.getElementById("qFTabS"), tE = document.getElementById("qFTabE");
    const G = s.fs != null && ol ? gridGeo(ol, fCols(ol), Q_STEP) : null;
    if (!G) { if (L) L.innerHTML = ""; if (tS) tS.hidden = tE.hidden = true; s.fbv = null; s.fbTw = null; return; }
    const kS = fIdx(s.fs), kE = fIdx(s.fe - 1e-3);
    let a = gridFl(G, kS), e = gridFl(G, kE) + G.cw[kE % G.cols];
    const d = s.fdrag;
    if (d && d.moved && d.flow != null) { if (d.which === "end") e = Math.max(a + 1, d.flow); else a = Math.min(e - 1, d.flow); }
    const to = {s: a, e}, key = `${G.cols}:${G.rowW}:${G.rowH}:${G.x0}:${G.top0}:${ol.offsetTop}:${s.fblank}`, cur = s.fbv;
    tS.hidden = tE.hidden = false;
    const draw = v => {
      const dr = d && d.moved ? d.which : null;
      const ps = bandPieces(G, v, bandHalves(G, kS, kE, dr !== "start" && fSplit("start"), dr !== "end" && fSplit("end")));
      if (!ps.length) return;
      fTabText();
      bandDraw(G, ps, L, tS, tE, ol.offsetTop);
      tS.setAttribute("aria-valuetext", shortTime(Math.floor(s.fs)));
      tE.setAttribute("aria-valuetext", shortTime(Math.floor(s.fe)));
    };
    if (!cur || cur.key !== key || Motion.reduced() || (d && d.moved) || (Math.abs(cur.s - to.s) < .5 && Math.abs(cur.e - to.e) < .5)) {
      s.fbTw = null; s.fbv = {...to, key}; draw(to); return;
    }
    if (s.fbTw && s.fbTw.to.s === to.s && s.fbTw.to.e === to.e) { draw(s.fbv); return; }
    const from = {s: cur.s, e: cur.e}, t0 = performance.now(), job = s.fbTw = {to}, D = Motion.ms("base");
    const step = now => {
      if (st !== s || s.fbTw !== job || !L.isConnected) return;
      const q = Math.min(1, (now - t0) / (D || 1)), k = Motion.ease(q);
      s.fbv = {s: from.s + (to.s - from.s) * k, e: from.e + (to.e - from.e) * k, key};
      draw(s.fbv);
      if (q < 1) requestAnimationFrame(step); else s.fbTw = null;
    };
    requestAnimationFrame(step);
  }
  // The tabs' words: the edge's time while dragged, `End · Cut` while a
  // snap holds that edge inside its frame, else Start / End (Find's).
  function fTabText() {
    const s = st, nt = s.fnotes || {};
    for (const [id, which, name] of [["qFTabS", "start", "Start"], ["qFTabE", "end", "End"]]) {
      const tab = document.getElementById(id), v = which === "end" ? s.fe : s.fs, n = nt[which];
      if (n && (Math.abs(n.t - v) > 1e-6 || !fSplit(which))) delete nt[which];
      const txt = s.fdrag && s.fdrag.which === which && s.fdrag.moved ? shortTime(Math.round(v)) : nt[which] ? nt[which].text : name;
      if (tab.textContent !== txt) tab.textContent = txt;
    }
  }
  // An edge moved to t by a snap or a step (kind: what it stuck to, for the
  // tab; null for a frame step). Within the item, a tenth from the other edge.
  function fSetEdge(which, t, kind) {
    const s = st;
    t = holdEdge(which, t, s.fs, s.fe, lim().max).v;     // a snap or step never takes it past the max
    if (which === "start") s.fs = Math.max(0, Math.min(t, s.fe - .1));
    else s.fe = Math.min(s.d.duration, Math.max(t, s.fs + .1));
    const v = which === "end" ? s.fe : s.fs;
    if (s.fnotes) delete s.fnotes[which];
    if (kind && fSplit(which)) (s.fnotes || (s.fnotes = {}))[which] = {t: v, text: `${which === "end" ? "End" : "Start"} · ${kind}`};
    s.fstage = 2;
    paint();
  }
  const fPts = which => snapPoints(which, st.cuts, st.fr || 24, st.track);
  // Let go of a tab (magnet on): the nearest cut or line edge within 2 s;
  // cuts asked for there, and a nearer one wins when they come if nothing
  // moved meanwhile.
  function fRelease(which) {
    const s = st, v = which === "end" ? s.fe : s.fs;
    const p0 = relPick(fPts(which), which, v);
    if (p0) { fSetEdge(which, p0.t, p0.kind); }
    const after = [s.fs, s.fe];
    cutsNear(v).then(got => {
      if (!got || st !== s || s.fdrag || s.fs !== after[0] || s.fe !== after[1]) return;
      const p1 = relPick(fPts(which), which, v);
      if (p1 && (!p0 || p1.at !== p0.at)) { fSetEdge(which, p1.t, p1.kind); }
    });
  }
  // The step arrows on a frames tab (refine.js → Step, with this screen's
  // state): › / ‹ to the next cut or line edge that way, held a frame at a time.
  function fStepAd(s) {
    return {
      snap: (which, dir) => {
        const cur = which === "end" ? s.fe : s.fs;
        let best = null;
        for (const p of fPts(which)) if (dir > 0 ? p.t > cur + 1e-3 : p.t < cur - 1e-3)
          if (!best || Math.abs(p.t - cur) < Math.abs(best.t - cur) - 1e-6 || (Math.abs(p.t - best.t) < 1e-6 && p.kind === "Cut")) best = p;
        if (!best || (which === "start" ? best.t > s.fe - .1 : best.t < s.fs + .1)) return;
        fSetEdge(which, best.t, best.kind);
      },
      frame: (which, dir) => fSetEdge(which, Math.round(((which === "end" ? s.fe : s.fs) + dir / (s.fr || 24)) * 1000) / 1000, null),
      alive: which => st === s && s.mode === "frames" && s.fs != null && s.flast === which && !s.fdrag,
      shown: which => { cutsNear(which === "end" ? s.fe : s.fs); },
      hidden: () => {},
    };
  }
  // Dragging a frames tab: Find's (frames.js → fWireTab) on this grid.
  function fWire(tab) {
    const which = tab.dataset.which;
    const geo = () => { const ol = document.getElementById("qFrames"); return ol ? {ol, G: gridGeo(ol, fCols(ol), Q_STEP)} : {}; };
    // The finger in the grid's coordinates.
    const inGrid = (ol, cx, cy) => { const r = ol.getBoundingClientRect(); return [cx - r.left, cy - r.top]; };
    const place = d => {
      const {ol, G} = geo();
      if (!G) return;
      const [x, y] = inGrid(ol, d.cx + d.ox, d.cy + d.oy);
      const k = Math.max(st.fblank, gridKAt(G, x, y, ol.children.length));
      if (k === d.k) return;
      d.k = k;
      const s = st, t = +ol.children[k].dataset.t;
      if (which === "start") s.fs = Math.max(0, Math.min(t, s.fe - Q_STEP));
      else s.fe = Math.max(Math.min(s.d.duration, t + Q_STEP), s.fs + Math.min(Q_STEP, s.d.duration - s.fs));
      // A hard stop at the max, as Find's: the edge stays, the finger goes on.
      const h = holdEdge(which, which === "end" ? s.fe : s.fs, s.fs, s.fe, lim().max);
      if (which === "end") s.fe = h.v; else s.fs = h.v;
      d.hit = h.hit;
      paintBar();
    };
    // The band's end under the finger, held within the edge frame.
    const live = d => {
      const {ol, G} = geo(), s = st;
      if (!G || !d.moved) return;
      const [x, y] = inGrid(ol, d.cx + d.ox, d.cy + d.oy);
      const kk = which === "end" ? fIdx(s.fe - 1e-3) : fIdx(s.fs), t0 = gridFl(G, kk);
      if (d.hit) { d.flow = null; paintFrames(); return; }      // held at the max: the band stays on its edge
      d.flow = Math.max(t0, Math.min(t0 + G.cw[kk % G.cols], gridRow(G, y) * G.rowW + Math.max(0, Math.min(G.rowW, x - G.x0))));
      paintFrames();
    };
    // Near the grid's top or bottom it scrolls, slow at first (Find's).
    const loop = d => {
      if (!st || st.fdrag !== d) return;                // left the screen mid-drag
      const g = document.getElementById("qScroll"), r = g.getBoundingClientRect(), edge = Math.min(28, r.height / 6);
      if (d.moved) {
        let dir = d.cy < r.top + edge ? -1 : d.cy > r.bottom - edge ? 1 : 0;
        if (d.hit && dir === (which === "end" ? 1 : -1)) dir = 0;   // not further the way the held edge can't follow
        if (!dir) d.inEdge = 0;
        else {
          const now = performance.now();
          if (!d.inEdge || d.edgeDir !== dir) { d.inEdge = now; d.edgeDir = dir; }
          const held = now - d.inEdge, deep = Math.min(1, (dir < 0 ? r.top + edge - d.cy : d.cy - (r.bottom - edge)) / edge);
          const v = held < 150 ? 0 : Math.min(10, 1 + (held - 150) / 120) * (.5 + deep / 2);
          if (v) { g.scrollTop += dir * v; place(d); live(d); }
        }
      }
      d.raf = requestAnimationFrame(() => loop(d));
    };
    tab.addEventListener("pointerdown", e => {
      const s = st;
      if (e.button || !s || s.fs == null) return;
      e.preventDefault();
      e.stopPropagation();
      try { tab.setPointerCapture(e.pointerId); } catch {}
      if (s.fopt != null) fOpt(null);
      Step.hide();
      const k0 = which === "start" ? fIdx(s.fs) : fIdx(s.fe - 1e-3);
      const fr = document.getElementById("qFrames").children[k0].querySelector(".frs-img").getBoundingClientRect();
      const note = s.fnotes && s.fnotes[which];
      if (note) delete s.fnotes[which];
      const d = s.fdrag = {which, cx: e.clientX, cy: e.clientY, x0: e.clientX, y0: e.clientY, moved: false, k: k0, t0: performance.now(), flow: null, note,
                           oy: fr.top + fr.height / 2 - e.clientY, ox: (which === "end" ? fr.right - .5 : fr.left + .5) - e.clientX};
      s.flast = which;
      tab.classList.add("active");
      d.raf = requestAnimationFrame(() => loop(d));
    });
    tab.addEventListener("pointermove", e => {
      const d = st && st.fdrag;
      if (!d || d.which !== which) return;
      if (!d.moved && Math.hypot(e.clientX - d.x0, e.clientY - d.y0) > 10) { d.moved = true; fTabText(); }
      d.cx = e.clientX; d.cy = e.clientY;
      if (d.moved) { place(d); live(d); }
    });
    const end = () => {
      const s = st, d = s && s.fdrag;
      if (!d || d.which !== which) return;
      cancelAnimationFrame(d.raf);
      s.fdrag = null;
      tab.classList.remove("active");
      s.fstage = 2;
      if (d.moved && magnetOn()) fRelease(which);
      if (d.note && !(s.fnotes && s.fnotes[which]) && Math.abs(d.note.t - (which === "end" ? s.fe : s.fs)) < 1e-6)
        (s.fnotes || (s.fnotes = {}))[which] = d.note;
      paint();
      nearTop();
      if (!d.moved && stepTap(d)) Step.show(which, tab, fStepAd(s));     // a quick tap: the step arrows
    };
    tab.addEventListener("pointerup", end);
    tab.addEventListener("pointercancel", end);
    // ←/→ (↑/↓) a frame.
    tab.addEventListener("keydown", e => {
      const k = {ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1}[e.key], s = st;
      if (!k || !s || s.fs == null) return;
      e.preventDefault();
      // A frame either way, never back past where it was (a snap can leave
      // the edges under a frame apart): a tenth from the other edge at most.
      if (which === "start") s.fs = Math.max(0, Math.min(Math.max(s.fs, s.fe - Q_STEP), s.fe - .1, s.fs + k * Q_STEP));
      else s.fe = Math.min(s.d.duration, Math.max(Math.min(s.fe, s.fs + Q_STEP), s.fs + .1, s.fe + k * Q_STEP));
      const h = holdEdge(which, which === "end" ? s.fe : s.fs, s.fs, s.fe, lim().max);
      if (which === "end") s.fe = h.v; else s.fs = h.v;
      s.flast = which;
      paint();
    });
  }
  // Under the list: the range and its length, Export / Share, Full editor.
  function paintBar() {
    const s = st, r = range();
    const sum = document.getElementById("qSum"), w = document.getElementById("qWatch"), f = document.getElementById("qFull");
    if (!sum || !w || !f) return;
    // The length in the Clip screen's colours and words (shared.js → lenTone):
    // amber past the long-clip length, red with "(Max)" at the max.
    const L = lim(), len = r ? r.end - r.start : 0, tn = r ? lenTone(len, L) : {tone: "", mix: 0, over: false};
    sum.innerHTML = r ? `${shortTime(r.start)}–${shortTime(r.end)} · <b data-tone="${tn.tone}" style="--mix:${tn.mix}%">${lenHtml(len, L, x => shortTime(Math.round(x)))}</b>` : "";
    w.disabled = !r || s.busy || tn.over;
    w.innerHTML = s.busy ? `Preparing${DOTS}` : "Export / Share";
    const full = `#/clip/now/${encodeURIComponent(s.sk)}`;
    const t3 = x => +x.toFixed(3);
    // &rk: the item shown here, so the Clip screen can tell when the session
    // has moved on to the next episode.
    const rk = s.d && s.d.rating_key != null ? `&rk=${encodeURIComponent(s.d.rating_key)}` : "";
    f.href = !r ? full : (r.frames || r.stop || r.i >= s.lines.length ? `${full}?range=${t3(r.start)}-${t3(r.end)}` : `${full}?at=${s.lines[r.i].s}-${s.lines[r.j].e}`) + rk;
  }

  // The hint's row goes once it has nothing to say (after a pick it would be
  // dead space over the lines and frames). The list's scroll takes up the
  // change, so the rows on screen stay where they are and the room appears
  // at the top.
  function setHint(hint, text) {
    if (hint.textContent === text && hint.classList.contains("gone") === !text) return;
    const sc = document.getElementById("qScroll"), y0 = sc ? sc.getBoundingClientRect().top : 0, t0 = sc ? sc.scrollTop : 0;
    hint.textContent = text;
    hint.classList.toggle("gone", !text);
    // From where it was, not where it is: at the list's end the browser has
    // already pulled the scroll back as the box grew.
    if (sc) { const dy = sc.getBoundingClientRect().top - y0; if (dy) sc.scrollTop = t0 + dy; }
  }

  function paint() {
    const s = st;
    if (s && s.mode === "frames") { paintFrames(); syncFromFrames(); return; }
    const wrap = document.getElementById("qWrap");
    if (!s || !wrap) return;
    const hint = document.getElementById("qHint"), svg = document.getElementById("qBox");
    const tS = document.getElementById("qTabS"), tE = document.getElementById("qTabE");
    // The tap hint only before anything is picked.
    const r = range();
    setHint(hint, s.stage === 0 ? "Tap the first line" : r && r.silent ? "No dialogue in clip" : "");
    const rows = [...document.querySelectorAll("#qList li[data-k]")];
    rows.forEach((li, k) => li.classList.toggle("in", s.i != null && k >= s.i && k <= s.j));
    svg.setAttribute("width", wrap.offsetWidth);
    svg.setAttribute("height", wrap.offsetHeight);
    tS.hidden = tE.hidden = !r || r.silent;
    if (r && !r.silent) {
      let T = rows[s.i].offsetTop, B = rows[s.j].offsetTop + rows[s.j].offsetHeight;
      // Under a finger the dragged edge is the finger (as in Dialogue mode);
      // it settles on the line boundary when let go.
      if (s.drag && s.drag.y != null) {
        if (s.drag.which === "start") T = s.drag.y; else B = s.drag.y;
        s.tw = null; s.vis = {T, B}; drawBox(T, B);
      } else glideBox(T, B);
      for (const [t, w] of [[tS, "start"], [tE, "end"]]) {
        t.classList.toggle("active", !!s.drag && s.drag.which === w);
        t.setAttribute("aria-valuetext", shortTime(w === "start" ? r.start : r.end));
      }
    } else { svg.innerHTML = ""; s.vis = null; s.tw = null; }
    paintBar();
    syncFromLines();
  }

  // The box and its tabs glide to a new pair of lines (Dialogue mode's easing,
  // shorter while dragging so it keeps up with the finger); the first
  // drawing and a resize go straight there.
  function drawBox(T, B) {
    const wrap = document.getElementById("qWrap"), svg = document.getElementById("qBox");
    const tS = document.getElementById("qTabS"), tE = document.getElementById("qTabE");
    if (!wrap) return;
    const L = 15, Rr = wrap.offsetWidth - 15, R = Math.min(RAD, (B - T) / 2);
    svg.innerHTML = `<path class="bx" d="M${L + R},${T} L${Rr - R},${T} A${R},${R} 0 0 1 ${Rr},${T + R} L${Rr},${B - R}
      A${R},${R} 0 0 1 ${Rr - R},${B} L${L + R},${B} A${R},${R} 0 0 1 ${L},${B - R} L${L},${T + R} A${R},${R} 0 0 1 ${L + R},${T} Z"/>`;
    tS.style.transform = `translate(${L + R + INSET}px, ${T - tS.offsetHeight / 2}px)`;
    tE.style.transform = `translate(${Rr - R - INSET - tE.offsetWidth}px, ${B - tE.offsetHeight / 2}px)`;
  }
  function glideBox(T, B) {
    const s = st, from = s.vis;
    s.goal = {T, B};
    if (!from || Motion.reduced() || (Math.abs(from.T - T) < .5 && Math.abs(from.B - B) < .5)) {
      s.tw = null; s.vis = {T, B}; drawBox(T, B); return;
    }
    if (s.tw) { s.tw.from = {...s.vis}; s.tw.t0 = performance.now(); return; }   // retarget mid-glide
    const job = s.tw = {from: {...from}, t0: performance.now()}, mine = s, ms = Motion.ms(s.drag ? "quick" : "base");
    const step = now => {
      if (st !== mine || s.tw !== job) return;
      // Aim at where the lines are now (they move while line buttons open or close).
      const rows = s.i == null ? [] : document.querySelectorAll("#qList li[data-k]");
      const live = rows[s.i] && rows[s.j] ? {T: rows[s.i].offsetTop, B: rows[s.j].offsetTop + rows[s.j].offsetHeight} : null;
      const q = Math.min(1, (now - job.t0) / (ms || 1)), k = Motion.ease(q), g = live || s.goal;
      s.vis = {T: job.from.T + (g.T - job.from.T) * k, B: job.from.B + (g.B - job.from.B) * k};
      drawBox(s.vis.T, s.vis.B);
      if (q < 1) requestAnimationFrame(step); else s.tw = null;
    };
    requestAnimationFrame(step);
  }

  // Drag a tab line by line (the row under the finger); ↑/↓ on a focused tab.
  function wireTab(tab) {
    const which = tab.dataset.which;
    const rowAt = y => {
      const rows = [...document.querySelectorAll("#qList li[data-k]")];
      let k = rows.findIndex(li => y < li.offsetTop + li.offsetHeight);
      if (k < 0) k = rows.length - 1;
      return k;
    };
    const set = k => {
      const s = st;
      if (which === "start") { const i = Math.max(0, Math.min(k, s.j)); if (i !== s.i) s.startT = null; s.i = i; }
      else { const j = Math.min(document.querySelectorAll("#qList li[data-k]").length - 1, Math.max(k, s.i)); if (j !== s.j) s.endT = null; s.j = j; }
      s.stage = 2;
      s.held = holdLines(which) ? which : null;     // a hard stop at the max, as Find's lines
      paint();
    };
    tab.addEventListener("pointerdown", e => {
      if (e.button || !st) return;
      e.preventDefault();
      tab.setPointerCapture(e.pointerId);
      if (st.opt != null) setOpt(null);
      st.drag = {which, y: null};
      paint();
    });
    tab.addEventListener("pointermove", e => {
      if (!st || !st.drag) return;
      const wrap = document.getElementById("qWrap"), sc = document.getElementById("qScroll");
      const rows = [...document.querySelectorAll("#qList li[data-k]")], s = st;
      // Near the list's top or bottom it scrolls under the finger.
      // Not further the way an edge held at the max can't follow.
      const sr = sc.getBoundingClientRect(), held = s.held === which;
      if (e.clientY < sr.top + 40 && !(held && which === "start")) sc.scrollTop -= 8;
      else if (e.clientY > sr.bottom - 40 && !(held && which === "end")) sc.scrollTop += 8;
      let y = e.clientY - wrap.getBoundingClientRect().top;
      // The edges keep 24 px apart and stay within the first and last line.
      const first = rows[0].offsetTop, last = rows[rows.length - 1].offsetTop + rows[rows.length - 1].offsetHeight;
      if (which === "start") y = Math.max(first, Math.min(y, rows[s.j].offsetTop + rows[s.j].offsetHeight - 24));
      else y = Math.min(last, Math.max(y, rows[s.i].offsetTop + 24));
      // The line the edge is in joins the clip (Start: from its top; End: to its bottom).
      set(rowAt(which === "start" ? y : y - 1));
      // Held at the max: the box's edge stays on the last line that fits.
      if (s.held === which) y = which === "end" ? Math.min(y, rows[s.j].offsetTop + rows[s.j].offsetHeight) : Math.max(y, rows[s.i].offsetTop);
      s.drag.y = y;
      paint();
    });
    const up = () => { if (st && st.drag) { st.drag = null; st.held = null; paint(); nearTop(); } };
    tab.addEventListener("pointerup", up);
    tab.addEventListener("pointercancel", up);
    tab.addEventListener("keydown", e => {
      const d = {ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1}[e.key];
      if (!d || !st) return;
      e.preventDefault();
      if (st.opt != null) setOpt(null);
      set((which === "start" ? st.i : st.j) + d);
    });
  }

  async function watch(confirmed) {
    const s = st, r = range();
    if (!s || !r || s.busy) return;
    const mine = s;
    const lim = (s.d.limits && s.d.limits.max_height) || 2160;
    const height = Math.min(resPref(), lim);  // the gear's Default resolution, within the account's cap
    s.busy = true; paint();
    try {
      const job = await api("/api/clips", {method: "POST", body: JSON.stringify({
        session_key: s.sk, rating_key: Number(s.d.rating_key), start: r.start, end: r.end, subs: null, sub_id: null, vault: false,
        height, audio_index: s.d.audio ? s.d.audio.index : null, confirmed, ...testLimits()})});
      if (st !== mine) return;
      Motion.give("export", true);
      location.hash = `#/done/${job.id}/now/${encodeURIComponent(s.sk)}`;
    } catch (e) {
      if (st !== mine) return;
      s.busy = false; paint();
      const err = document.getElementById("qErr");
      if (e.status === 409 && e.body && e.body.confirm) {
        err.innerHTML = `${esc(e.body.confirm)} <button class="linkbtn" id="qAnyway" type="button">Export anyway</button>`;
        document.getElementById("qAnyway").addEventListener("click", () => watch(true));
      } else err.textContent = e.message;
    }
  }

  return {show};
})();

export {
  Quick
};
