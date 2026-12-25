// Media Clips: Animation durations and the owner's Dev panel (test limits, preview sound lead, frame log).

import {shortTime} from "./util.js";   // load order
import {Me} from "./account.js";
import {esc} from "./core.js";

// ---------- Motion tokens ----------
// Four durations for every animation (written to :root as --m-<name> for
// the styles; scripts read Motion.ms(name); all 0 with reduced motion), two curves, and the waits that
// aren't motions. Also the owner's Dev panel state (test limits, preview
// sound override, its folds and dock).
// Refine's snap tuning (Dev panel → Snap zones): the most each may be set to.
// zone: px. speed: the flick guard, hundredths of a px per ms. still: ms.
const SNAP_TUNE_MAX = {zone: 60, speed: 300, still: 500};
// [key, label, min, max, step, shipped]
const SNAP_SLIDERS = [["speed", "Speed", 5, 200, 5, 60], ["still", "Pause", 20, 300, 10, 60]];
const snapOut = (k, v) => (k === "speed" ? `${(v / 100).toFixed(2)} px/ms` : `${v} ms`);
const MotionTokens = (() => {
  const DEF = {
    quick: 120,       // press and colour feedback, chevrons, a let-go handle settling
    base: 200,        // fades, small moves, screen changes, sheets' contents
    move: 250,        // Find ⇄ Refine, the selection swap, a switch's highlight, the bar into the button
    flash: 350,       // the play/pause flash, the length-limit pulse
  };
  // Not motions: how long something waits (ms).
  const WAIT = {
    "play-hint": 2500,     // the preview pane's play glyph stays this long after a pause
    "end-runup": 1500,     // previewing, End let go: this much plays up to End (0 = off; Start plays from Start)
    "one-letter": 3000,    // one letter in the search box: the note waits this long
    "short-word": 1500,    // a last word of 1-2 letters that finds nothing: the results before it stay this long
    "search-busy": 500,    // a search still running this long: the bar under the box, older results dimmed
    "search-slow": 5000,   // and this long: Still searching…
  };
  const CURVE = {out: "cubic-bezier(.2,.7,.2,1)", in: "cubic-bezier(.4,0,.6,1)"};
  const KEY = "motionTuning";
  const load = () => {
    try { const v = JSON.parse(localStorage.getItem(KEY) || "{}"); return v && typeof v === "object" ? v : {}; }
    catch { return {}; }
  };
  const TEST_MAX = 120;
  // Whatever is stored, only well-formed values come back (a bad entry, or
  // a key the panel doesn't use, is dropped).
  function clean(v) {
    // Testing: the owner's test length limits, in minutes (0 = off).
    const test = {};
    for (const k of ["max", "conf"]) {
      const x = v.test && v.test[k];
      if (Number.isFinite(x) && x > 0 && x <= TEST_MAX && Math.round(x * 2) === x * 2) test[k] = x;
    }
    // Dev panel folds: which sections are open; all closed by default.
    const folds = {};
    for (const [k, x] of Object.entries(v.folds && typeof v.folds === "object" ? v.folds : {})) if (x === true) folds[k] = true;
    return {test, folds, panel: v.panel === true, panelOpen: v.panelOpen !== false, dock: v.dock === "top" ? "top" : "bottom",
            delay: Number.isFinite(v.delay) && v.delay > 0 && v.delay <= 2 ? v.delay : 0, snapZones: v.snapZones === true,
            snapTune: Object.fromEntries(Object.entries(SNAP_TUNE_MAX).map(([k, mx]) => [k, v.snapTune && Number.isFinite(v.snapTune[k]) && v.snapTune[k] >= 0 && v.snapTune[k] <= mx ? v.snapTune[k] : 0]))};
  }
  let saved = clean(load());
  // The panel's values apply only while the owner has it on (DevPanel turns
  // this on after sign-in): closing it, or anyone else on this browser, gets
  // none of them. The stored values wait for the panel to reopen.
  let active = false;
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(saved)); } catch { /* private window */ } };
  save();
  function bezierOf(c) {
    const v = (String(c).match(/-?[\d.]+/g) || []).map(Number);
    return v.length === 4 && v.every(Number.isFinite) ? v : [.2, .7, .2, 1];
  }
  // Reduced motion (the system setting): every duration is 0, in scripts
  // (ms) and in the styles (--m-*, written here inline, so a CSS media rule
  // couldn't override them). A cue that must stay visible for a moment
  // reads hold() instead: its time is the same either way.
  const rm = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
  const ms = n => (rm && rm.matches ? 0 : DEF[n] ?? DEF.base);
  const r = document.documentElement.style;
  const write = () => { for (const n of Object.keys(DEF)) r.setProperty(`--m-${n}`, `${ms(n)}ms`); };
  write();
  if (rm && rm.addEventListener) rm.addEventListener("change", write);
  r.setProperty("--e-out", CURVE.out);
  r.setProperty("--e-in", CURVE.in);
  return {
    DEF, CURVE, WAIT,
    ms,
    hold: n => DEF[n] ?? DEF.base,
    wait: n => WAIT[n] ?? 0,
    curve: k => CURVE[k],
    bezierOf,
    get panel() { return !!saved.panel; },
    get active() { return active; },
    setActive(v) { active = !!v; },
    // Testing: minutes as set (0 = off), and in seconds while the panel is on (else null).
    test: k => saved.test[k] || 0,
    setTest(k, v) {
      v = Math.round(Number(v) * 2) / 2;
      if (!Number.isFinite(v) || v <= 0) delete saved.test[k]; else saved.test[k] = Math.min(v, TEST_MAX);
      save();
    },
    testLimits: () => (active ? {max: Math.round((saved.test.max || 0) * 60), conf: Math.round((saved.test.conf || 0) * 60)} : null),
    // Preview sound: a lead override in seconds (0 = the default), while the panel is on.
    get delay() { return active ? saved.delay : 0; },
    get delaySet() { return saved.delay; },
    // Snap zones drawn on Refine's strip while dragging.
    get snapZones() { return active && !!saved.snapZones; },
    get snapZonesSet() { return !!saved.snapZones; },
    setSnapZones(v) { saved.snapZones = !!v; save(); },
    // Snapping widths in px (0 = the shipped value), while the panel is on.
    get snapTune() { return active ? saved.snapTune : {}; },
    get snapTuneSet() { return saved.snapTune; },
    setSnapTune(k, v) { v = Math.round(Number(v)); saved.snapTune[k] = Number.isFinite(v) && v > 0 && k in SNAP_TUNE_MAX ? Math.min(v, SNAP_TUNE_MAX[k]) : 0; save(); },
    setDelay(v) { v = Math.round(Number(v) * 100) / 100; saved.delay = Number.isFinite(v) && v > 0 ? Math.min(v, 2) : 0; save(); },
    fold: k => saved.folds[k] === true,
    setFold(k, open) { if (open) saved.folds[k] = true; else delete saved.folds[k]; save(); },
    setPanel(on) { saved.panel = !!on; save(); active = !!on; },
    get open() { return saved.panelOpen !== false; },
    get dock() { return saved.dock === "top" ? "top" : "bottom"; },
    setDock(v) { saved.dock = v; save(); },
    setOpen(v) { saved.panelOpen = !!v; save(); },
    reset() { saved = clean({panel: saved.panel, panelOpen: saved.panelOpen, dock: saved.dock, folds: saved.folds}); save(); },
  };
})();

// ---------- Dev panel (owner only): preview sound, frame log, test limits ----------
// A dock over every screen (Settings → Dev panel).
// Preview sound past End. On a phone the player renders its sound ahead
// of the clock it reports, so a preview stopped at End would let the next
// line's first words through. Where the browser lets the page feed the player
// (TRIM_OK below), it's given the sound only up to End and nothing is
// timed. Elsewhere (the fallback: an older Safari, a preview whose parts
// failed) the preview mutes itself a fixed lead before End (apTail):
// 0.25 s, 0.55 s on iPhone (the sound comes about 0.6 s behind the picture
// there); the Dev panel overrides it. The lead isn't measured from the
// output's reported delay: that number can't be trusted over Bluetooth, and
// reading it can stutter playback.
const IPHONE = /iP(hone|od|ad)/.test(navigator.platform || navigator.userAgent)
  || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
// The preview player can be given the sound only up to End
// (preview.js → Trim) where the browser lets the page feed it: Media Source
// Extensions in Chrome and Firefox; in Safari, Apple's own kind, Managed
// Media Source (iPhone, iPad and Mac from Safari 17.1; the browser may
// drop what it holds when memory is short, which Trim watches for). Not an
// older Safari's plain MediaSource (Mac and iPad before 17): untested, so
// it keeps the one file and the lead below. TRIM_MS is the class to use.
const SAFARI = IPHONE || /^((?!chrome|chromium|android|crios|fxios|edg).)*safari/i.test(navigator.userAgent);
const TRIM_MS = typeof ManagedMediaSource === "function" ? ManagedMediaSource
  : !SAFARI && typeof MediaSource === "function" ? MediaSource : null;
const TRIM_OK = !!TRIM_MS && typeof URL.createObjectURL === "function"
  && TRIM_MS.isTypeSupported('audio/mp4; codecs="mp4a.40.2"');
const AudioDelay = {
  DEFAULT: IPHONE ? .55 : .25,
  get s() { return MotionTokens.delay || this.DEFAULT; },
};

// Whether this browser plays previews with the lead (the fallback): from
// the start where the sound can't be trimmed, or once a preview fell back.
const SoundFallback = (() => {
  let needed = !TRIM_OK;
  return {
    get needed() { return needed; },
    need() { if (!needed) { needed = true; DevPanel.note(); } },
  };
})();

// Layout readout (a dev tool for the Clip screen's stray scroll on an
// Android phone): the numbers that decide whether the
// screen fits, read on the device (headless fits exactly; the phone still
// scrolls a few px in Refine in the installed app and in Find in Firefox).
const LayoutRead = (() => {
  let text = "";
  const f = (n, d = 2) => (Number.isFinite(n) ? n.toFixed(d) : "—");
  const inset = side => {
    const p = document.createElement("div");
    p.style.cssText = `position:fixed;top:0;visibility:hidden;padding-top:env(safe-area-inset-${side},0px)`;
    document.body.appendChild(p);
    const v = parseFloat(getComputedStyle(p).paddingTop) || 0;
    p.remove();
    return v;
  };
  function read() {
    const m = document.getElementById("app"), vv = window.visualViewport, html = document.documentElement;
    const mr = m.getBoundingClientRect(), cs = getComputedStyle(m);
    const L = [];
    L.push(`${navigator.userAgent.match(/(Firefox|Chrome)\/[\d.]+/)?.[0] || "?"} · ${matchMedia("(display-mode: standalone)").matches ? "installed" : "tab"} · dpr ${f(devicePixelRatio, 3)}`);
    L.push(`window ${innerWidth}×${f(innerHeight)} · vv ${vv ? `${f(vv.height)} @${f(vv.offsetTop)} ×${f(vv.scale, 2)}` : "—"} · html client ${html.clientHeight} rect ${f(html.getBoundingClientRect().height)}`);
    L.push(`page scrollY ${f(scrollY)} · html ${html.className || "—"} · insets top ${f(inset("top"))} bottom ${f(inset("bottom"))}`);
    L.push(`main .${m.className || "—"} rect ${f(mr.top)}→${f(mr.bottom)} (${f(mr.height)}) client ${m.clientHeight} scrollH ${m.scrollHeight} scrollTop ${f(m.scrollTop)} pad-b ${cs.paddingBottom}`);
    const c = document.getElementById("clip");
    if (c) {
      const cr = c.getBoundingClientRect();
      L.push(`#clip ${f(cr.top)}→${f(cr.bottom)} mb ${getComputedStyle(c).marginBottom} · end in box ${f(cr.bottom - mr.top + m.scrollTop + (parseFloat(getComputedStyle(c).marginBottom) || 0) + (parseFloat(cs.paddingBottom) || 0))}`);
      const be = document.getElementById("barEnd"), fill = document.getElementById("barFill"), a = document.getElementById("afterSel");
      if (be) L.push(`#barEnd top ${f(be.getBoundingClientRect().top)} · fill ${fill ? f(fill.getBoundingClientRect().height) : "—"} · bar ${a ? `${f(a.getBoundingClientRect().top)}→${f(a.getBoundingClientRect().bottom)} pad-b ${getComputedStyle(a).paddingBottom}${a.classList.contains("stuck") ? " stuck" : ""}` : "—"}`);
      const dl = c.querySelector(".dpanel");
      if (dl) L.push(`dpanel --dlist-h ${dl.style.getPropertyValue("--dlist-h") || "—"} rect ${f(dl.getBoundingClientRect().height)}`);
      // what's in the column, top to bottom, with the gap before each
      let prev = cr.top;
      const walk = (n, d) => {
        for (const k of n.children) {
          if (!k.getClientRects().length || getComputedStyle(k).position === "fixed") continue;
          const r = k.getBoundingClientRect(), s = getComputedStyle(k);
          L.push(`${"  ".repeat(d)}${k.tagName.toLowerCase()}${k.id ? "#" + k.id : ""}${typeof k.className === "string" && k.className ? "." + k.className.trim().split(/\s+/).slice(0, 2).join(".") : ""} ${f(r.top)}→${f(r.bottom)} (${f(r.height)})${Math.abs(r.top - prev) > .01 && d === 0 ? ` gap ${f(r.top - prev)}` : ""} m ${s.marginTop}/${s.marginBottom}`);
          if (d === 0) prev = r.bottom;
          if (d < 1 && (k.classList.contains("tlwrap") || k.classList.contains("panes"))) walk(k, d + 1);
        }
      };
      walk(c, 0);
    }
    text = L.join("\n");
    return text;
  }
  return {read, get text() { return text; }};
})();

// Preview frame log (a dev tool for a stray frame painted around a seek):
// what the preview put on screen around its seeks. Each painted
// frame (requestVideoFrameCallback) and each seek is kept, the last 200
// entries, and a frame is marked when it isn't where the clock says it
// should be: PAST (at or after End, or outside a GIF's loop) or JUMP (the
// first frame after a seek lands far from the seek's target, or a frame
// steps back without a seek). The theory under test: a seek between the
// preview's keyframes (one each half second) paints the keyframe for one
// frame before the frame asked for, so the flash is a frame from up to half
// a second earlier, not the next shot's.
const FrameLog = (() => {
  const rows = [];
  let seek = null, last = null, marks = 0, covers = 0;
  const fix = (n, d = 3) => (Number.isFinite(n) ? n.toFixed(d) : "—");
  const push = r => { rows.push(r); if (rows.length > 200) rows.shift(); };
  const ms = () => Math.round(performance.now()) % 100000;
  let refT = 0;
  const refresh = () => { if (!refT) refT = setTimeout(() => { refT = 0; DevPanel.note(); }, 400); };
  return {
    get marks() { return marks; },
    get covers() { return covers; },
    seek(target, why) { seek = {t: target, why, at: ms()}; push({k: "seek", at: ms(), t: target, why}); refresh(); },
    event(why, t) { push({k: "ev", at: ms(), t, why}); },
    cover(on) { if (on) covers++; push({k: "ev", at: ms(), why: on ? "cover on" : "cover off"}); refresh(); },
    // A frame painted at source time t, dt the frame length, end the clip's End (or a GIF's loop as [from, last]).
    frame(t, dt, end, loop) {
      let flag = "";
      if (loop ? (t < loop.from - .01 || t > loop.last + .01) : t >= end - .001) flag = "PAST";
      if (seek) {
        // Phones go on painting the old position for a moment after a seek
        // (seekGuard): frames that carry on from the last one aren't the
        // landing, and aren't jumps; the seek stays pending up to 300 ms.
        const carry = last != null && t >= last - .001 && t <= last + 2 * dt + .01;
        if (!carry || ms() - seek.at > 300) {
          if (Math.abs(t - seek.t) > 2 * dt + .01) flag = (flag ? flag + "+" : "") + "JUMP";
          seek = null;
        }
      } else if (last != null && t < last - 2 * dt - .01) flag = (flag ? flag + "+" : "") + "JUMP";
      last = t;
      if (flag) { marks++; refresh(); }
      push({k: "f", at: ms(), t, flag});
    },
    reset() { seek = null; last = null; },
    clear() { rows.length = 0; marks = 0; covers = 0; seek = null; last = null; },
    text() {
      return rows.length ? rows.map(r => r.k === "f" ? `${r.at} frame ${fix(r.t)}${r.flag ? " ← " + r.flag : ""}`
        : r.k === "seek" ? `${r.at} seek → ${fix(r.t)} (${r.why})` : `${r.at} ${r.why}${r.t != null ? " " + fix(r.t) : ""}`).join("\n")
        : "Nothing yet: play a preview.";
    },
    html() {
      return rows.length ? `${rows.length} entries, ${marks} marked frame${marks === 1 ? "" : "s"}, ${covers} cover${covers === 1 ? "" : "s"}.`
        : "Nothing yet: play a preview to End, or let a GIF loop.";
    },
  };
})();

const DevPanel = (() => {
  let root = null;
  const T = MotionTokens;
  // Testing: the owner's own length limits, as another user would have them,
  // while the panel is on (limitsOf / testLimits). Minutes, 0 = off.
  const testOut = v => (v ? `${shortTime(Math.round(v * 60))}` : "Off");
  function testHtml(k, label) {
    const v = T.test(k);
    return `<div class="mt-row${v ? " changed" : ""}" data-test="${k}">
      <div class="mt-lab"><span>${label}</span></div>
      <div class="mt-ctl"><input type="number" min="0" max="120" step="0.5" value="${v}" inputmode="decimal" aria-label="${label}, minutes">
        <output>${testOut(v)}</output><button type="button" class="mt-undo" aria-label="Off"${v ? "" : " hidden"}>↺</button></div>
    </div>`;
  }
  const tabText = () => `Dev${T.test("max") || T.test("conf") ? " · Test limits" : ""}`;
  const secs = v => `${v.toFixed(2)} s`;
  // The Preview sound readout.
  function delayHtml() {
    const o = T.delaySet;
    if (!SoundFallback.needed) return `<b>Sound trimmed at End.</b> The player is given the sound only up to End, so none past it can play, whatever the output's delay. No lead is used; the override does nothing here. (A preview that can't be loaded that way plays the one file and mutes a lead before End, as on iPhone.)`;
    return `Sound lead: <b>${secs(o || AudioDelay.DEFAULT)} (${o ? "override" : "default"})</b>. `
      + `The preview goes quiet this long before End: the phone plays sound this far behind the player's clock.`;
  }
  // Folds: open sliders get in the way of the readouts, and are easy to
  // brush on the way down. Each fold remembers its state.
  const fold = (k, title, body, sub = false) =>
    `<details class="mt-fold${sub ? " sub" : ""}" data-fold="${k}"${T.fold(k) ? " open" : ""}><summary>${title}</summary>${body}</details>`;
  function render() {
    root.className = T.open ? (T.dock === "top" ? "at-top" : "at-bottom") : "collapsed";
    root.innerHTML = `
      <button type="button" class="mt-tab" aria-expanded="${T.open}">${tabText()}</button>
      <div class="mt-body"${T.open ? "" : " hidden"}>
        <div class="mt-top">
          <span class="mt-title">Dev panel</span>
          <button type="button" data-act="dock" class="mt-grey" aria-label="Move the panel to the ${T.dock === "top" ? "bottom" : "top"}">${T.dock === "top" ? "↓" : "↑"}</button>
          <button type="button" data-act="hide" class="mt-grey" aria-label="Hide the panel">–</button>
          <button type="button" data-act="close" class="mt-grey" aria-label="Close the panel">✕</button>
        </div>
        <textarea class="mt-out" readonly hidden></textarea>
        <div class="mt-scroll">
          ${fold("sound", "Preview sound", `
            <p class="mt-note" id="mtDelay">${delayHtml()}</p>
            <div class="mt-row${T.delaySet ? " changed" : ""}" data-delay="1">
              <div class="mt-lab"><span>Lead override</span></div>
              <div class="mt-ctl"><input type="number" min="0" max="2" step="0.05" value="${T.delaySet}" inputmode="decimal" aria-label="Lead override, seconds">
                <output>${T.delaySet ? secs(T.delaySet) : "Default"}</output><button type="button" class="mt-undo" aria-label="Default"${T.delaySet ? "" : " hidden"}>↺</button></div>
            </div>`)}
          ${fold("frames", `Preview frames${FrameLog.marks ? ` · ${FrameLog.marks} marked` : ""}`, `
            <p class="mt-note" id="mtFrames">${FrameLog.html()}</p>
            <div class="mt-tools"><span class="mt-lab">Log</span><button type="button" data-act="frames-clear" class="mt-grey">Clear</button><button type="button" data-act="frames-copy">Copy</button></div>`)}
          ${fold("layout", "Layout", `
            <p class="mt-note">On the Clip screen: Read, then Copy (or screenshot). Read where it scrolls, scrolled to the top.</p>
            <div class="mt-tools"><span class="mt-lab">Numbers</span><button type="button" data-act="layout-read">Read</button><button type="button" data-act="layout-copy">Copy</button></div>
            <pre class="mt-note mt-pre" id="mtLayout">${esc(LayoutRead.text)}</pre>`)}
          ${fold("snap", `Snap zones${T.snapZonesSet ? " · on" : ""}`, `
            <p class="mt-note">Refine: while an edge is dragged, each snap point's zone (the magnet). Green: a zone. Orange: the one the edge sits on. Blue: the finger.</p>
            <label class="mt-tools"><span class="mt-lab">Show</span><input type="checkbox" data-act="snapzones"${T.snapZonesSet ? " checked" : ""}></label>
            <p class="mt-note">Width in px either side, empty or 0 = shipped (12).</p>
            ${[["zone", "Zone"]].map(([k, n]) => `<div class="mt-row${T.snapTuneSet[k] ? " changed" : ""}" data-snap="${k}">
              <div class="mt-lab"><span>${n}</span></div>
              <div class="mt-ctl"><input type="number" min="0" max="60" step="1" value="${T.snapTuneSet[k] || ""}" inputmode="numeric" aria-label="${n}, px"></div></div>`).join("")}
            <p class="mt-note">Catching (the flick guard). <b>Speed</b>: no new catch while the finger moves faster than this; lower = fewer catches on the way past, and a slower finger needed to catch. <b>Pause</b>: how long without a move counts as stopped, which always catches. Shipped: 0.60 px/ms, 60 ms.</p>
            ${SNAP_SLIDERS.map(([k, n, lo, hi, step, ship]) => `<div class="mt-row${T.snapTuneSet[k] ? " changed" : ""}" data-snapr="${k}">
              <div class="mt-lab"><span>${n}</span></div>
              <div class="mt-ctl"><input type="range" min="${lo}" max="${hi}" step="${step}" value="${T.snapTuneSet[k] || ship}" aria-label="${n}">
                <output>${snapOut(k, T.snapTuneSet[k] || ship)}</output><button type="button" class="mt-undo" data-act="snap-undo" aria-label="Shipped"${T.snapTuneSet[k] ? "" : " hidden"}>↺</button></div></div>`).join("")}`)}
          ${fold("limits", `Test limits${T.test("max") || T.test("conf") ? " · on" : ""}`, `
            <p class="mt-note">Minutes, 0 = off. Applied to this account while the panel is on.</p>
            ${testHtml("conf", "Long-clip confirm")}
            ${testHtml("max", "Max clip length")}`)}
          <p class="mt-foot"><button type="button" data-act="reset" class="mt-grey">Reset all</button></p>
        </div>
      </div>`;
  }
  function onInput(e) {
    if (e.target.dataset.act === "snapzones") { T.setSnapZones(e.target.checked); render(); return; }
    const sr = e.target.closest("[data-snap]");
    if (sr && e.target.type === "number") { T.setSnapTune(sr.dataset.snap, e.target.value); sr.classList.toggle("changed", !!T.snapTuneSet[sr.dataset.snap]); return; }
    const rr = e.target.closest("[data-snapr]");
    if (rr && e.target.type === "range") {
      T.setSnapTune(rr.dataset.snapr, e.target.value);
      rr.classList.add("changed");
      rr.querySelector("output").textContent = snapOut(rr.dataset.snapr, +e.target.value);
      rr.querySelector(".mt-undo").hidden = false;
      return;
    }
    const row = e.target.closest(".mt-row");
    if (row && row.dataset.delay && e.target.type === "number") {
      T.setDelay(e.target.value);
      const v = T.delaySet;
      row.querySelector("output").textContent = v ? secs(v) : "Default";
      row.classList.toggle("changed", !!v); row.querySelector(".mt-undo").hidden = !v;
      note();
      return;
    }
    if (row && row.dataset.test && e.target.type === "number") {
      T.setTest(row.dataset.test, e.target.value);
      const v = T.test(row.dataset.test);
      row.querySelector("output").textContent = testOut(v);
      row.classList.toggle("changed", !!v); row.querySelector(".mt-undo").hidden = !v;
      tab();
      return;
    }
  }
  function tab() {
    root.querySelector(".mt-tab").textContent = tabText();
  }
  function note() {
    const n = root && root.querySelector("#mtDelay");
    if (n) n.innerHTML = delayHtml();
    const f = root && root.querySelector("#mtFrames");
    if (f) f.textContent = FrameLog.html();
  }
  // A fold opened or closed: remembered (toggle doesn't bubble; captured).
  function onToggle(e) {
    const d = e.target;
    if (d.matches && d.matches("details[data-fold]")) T.setFold(d.dataset.fold, d.open);
  }
  function onClick(e) {
    const b = e.target.closest("button");
    if (!b) return;
    const row = b.closest(".mt-row");
    if (b.classList.contains("mt-tab")) { T.setOpen(!T.open); render(); return; }
    if (b.classList.contains("mt-undo") && row) {
      if (row.dataset.test) T.setTest(row.dataset.test, 0);
      else if (row.dataset.delay) T.setDelay(0);
      else if (row.dataset.snapr) T.setSnapTune(row.dataset.snapr, 0);
      render(); return;
    }
    if (b.dataset.act === "reset") { T.reset(); render(); return; }
    if (b.dataset.act === "hide") { T.setOpen(false); render(); return; }
    if (b.dataset.act === "dock") { T.setDock(T.dock === "top" ? "bottom" : "top"); render(); return; }
    if (b.dataset.act === "close") { hide(); return; }
    if (b.dataset.act === "frames-clear") { FrameLog.clear(); render(); return; }
    if (b.dataset.act === "layout-read") { const o = root.querySelector("#mtLayout"); if (o) o.textContent = LayoutRead.read(); return; }
    if (b.dataset.act === "layout-copy") {
      const txt = LayoutRead.text || LayoutRead.read(), ta = root.querySelector(".mt-out");
      const shown = () => { ta.hidden = false; ta.value = txt; ta.select(); };
      (navigator.clipboard ? navigator.clipboard.writeText(txt) : Promise.reject())
        .then(() => { b.textContent = "Copied"; setTimeout(() => { if (b.isConnected) b.textContent = "Copy"; }, 1500); }, shown);
      return;
    }
    if (b.dataset.act === "frames-copy") {
      const txt = FrameLog.text(), ta = root.querySelector(".mt-out");
      const shown = () => { ta.hidden = false; ta.value = txt; ta.select(); };
      (navigator.clipboard ? navigator.clipboard.writeText(txt) : Promise.reject())
        .then(() => { b.textContent = "Copied"; setTimeout(() => { if (b.isConnected) b.textContent = "Copy"; }, 1500); }, shown);
    }
  }
  function show() {
    if (!Me.admin) return;
    T.setPanel(true);
    if (!root) {
      root = document.createElement("div");
      root.id = "devPanel";
      root.addEventListener("input", onInput);
      root.addEventListener("click", onClick);
      root.addEventListener("toggle", onToggle, true);
      document.body.appendChild(root);
    }
    render();
  }
  function hide() {
    T.setPanel(false);
    if (root) { root.remove(); root = null; }
  }
  // After every sign-in: the owner with the panel left on gets it back (and
  // its test limits and sound override); anyone else gets neither.
  const restore = () => {
    if (T.panel && Me.admin) show();
    else { T.setActive(false); if (root) { root.remove(); root = null; } }
  };
  return {show, hide, restore, note, get on() { return !!root; }};
})();

export {
  AudioDelay, DevPanel, FrameLog, MotionTokens, SoundFallback, TRIM_MS, TRIM_OK
};
