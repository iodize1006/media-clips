// Media Clips: The Done screen: export progress, then the clip.

import "./quick.js";   // load order
import {$app, esc, setAdjusting, SheetStep, sheetSwipe} from "./core.js";
import {Expand, XP_ICON, xpButtons} from "./expand.js";
import {Track} from "./usage.js";
import {Me} from "./account.js";
import {api, exactTime, fmtLeft, shortTime} from "./util.js";
import {DOTS, Motion} from "./shared.js";
import {loadStill, stillFig} from "./stills.js";
import {Nav} from "./main.js";
import {HomeScroll} from "./history.js";

// The last finished clip the Done screen showed: {back, job}. Adjust clip and
// Clip another part reopen its Clip screen with exactly this clip's settings,
// from the server's record, so a reload in between (Android often discards a
// backgrounded page after sharing) doesn't lose them.
let lastDone = null;
// The route the Done screen was opened from: a Clip screen (just exported)
// or History's Recent clips ("#/" or ""). Read by the Clip screen's Back.
let doneFrom = "";
const doneOrigin = () => doneFrom;
const Done = (() => {
  let cur = null;
  const downloaded = new Set();   // jobs downloaded this session: Download turns green
  const names = new Map();       // job -> the name typed in the File row (no extension), this session
  // Button icons.
  const svg = d => `<svg class="bi" viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${d}</g></svg>`;
  const ICO = {
    share: svg('<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4"/>'),
    dl: svg('<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>'),
    copy: svg('<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h8"/>'),
    edit: svg('<path d="M4 20h4L19 9l-4-4L4 16z"/>'),
    vault: svg('<rect x="3" y="5" width="18" height="15" rx="2"/><circle cx="12" cy="12.5" r="3.5"/><path d="M12 9v1M12 15v1"/>'),
    check: svg('<path d="M5 12.5l4.5 4.5L19 7.5" stroke-width="2.4"/>'),
  };

  // Share hands the file itself to the Android share sheet; only offered
  // where the browser can share files, not just links.
  const canShareFiles = (() => {
    try {
      return !!(navigator.canShare && navigator.canShare(
        {files: [new File([""], "clip.mp4", {type: "video/mp4"})]}));
    } catch { return false; }
  })();

  // back: "row/ROW/RK" or "now/SESSION", for Clip another part.
  function show(jobId, back, from = "") {
    // Where this Done screen was reached from, for the Clip screen Adjust
    // clip opens (its Back). Kept over the Done route's own replaces.
    if (!from.startsWith("#/done/")) doneFrom = from;
    $app.innerHTML = `
      <div class="topnav"><a class="back" href="#/">‹ History</a></div>
      <div id="done"><div class="msg">Loading${DOTS}</div></div>`;
    // fresh: opened straight from Export, so a finished clip gets the
    // bar-into-button finish, even when it was done before the first poll
    // (not when reopened from Recent clips).
    const me = cur = {jobId, back, timer: null, keepTimer: null, file: null, prog: 0, fresh: !!Motion.take("export")};
    HomeScroll.on("donebox");   // its own scroll box: the page never scrolls
    poll(me);
    // Leaving stops Share's download-ahead (otherwise each visit leaves a
    // whole clip downloading, on mobile data too).
    return () => { clearTimeout(me.timer); clearTimeout(me.keepTimer); if (me.shareAbort) me.shareAbort.abort(); cur = null; HomeScroll.off(); };
  }

  const alive = me => cur === me;
  const box = () => document.getElementById("done");
  // The range in whole seconds (10:47–11:06), like the player's own times.
  // Right: when a temporary clip is deleted, or In vault.
  const head = (job, right = "") => `<div class="donehead"><div class="dh-main"><div class="t">${esc(job.title)}</div>
    <div class="l">${esc(job.start != null && job.end != null ? `${shortTime(job.start)}–${shortTime(job.end)} · ${lenText(job)}` : job.range)}</div></div>${
    right ? `<div class="dh-exp" id="dhExp">${right}</div>` : ""}</div>`;
  const fmtSize = b => b >= 1e9 ? `${(b / 1e9).toFixed(2)} GB` : b >= 1e6 ? `${(b / 1e6).toFixed(b >= 1e8 ? 0 : 1)} MB`
    : `${Math.max(1, Math.round(b / 1e3))} KB`;
  const nav = (me, againLabel = "Clip another part") =>
    `${me.back ? `<a class="btn" href="#/clip/${me.back}">${againLabel}</a>` : ""}
     <a class="btn" href="#/">Done</a>`;

  async function poll(me) {
    let job;
    try {
      job = await api(`/api/jobs/${me.jobId}`);
    } catch (e) {
      if (!alive(me)) return;
      if (e.status === 0 || e.status >= 500) {
        // Network blip mid-encode: say so and keep trying.
        const s = box().querySelector(".status");
        if (s) s.textContent = `${e.message} Retrying${"…"}`;
        else box().innerHTML = `<div class="msg err">${esc(e.message)}</div>${nav(me)}`;
        me.timer = setTimeout(() => poll(me), 3000);
      } else {
        box().innerHTML = `<div class="msg err">${esc(e.message)}</div>${nav(me)}`;
      }
      return;
    }
    if (!alive(me) || me.cancelling) return;
    if (job.state !== "queued" && job.state !== "encoding" && job.state !== "done") me.fresh = false;
    if (!me.back && job.back) me.back = job.back;   // opened without the route tail
    me.job = job;
    if (job.state !== "queued" && job.state !== "encoding") document.getElementById("cancelArea")?.remove();
    if (job.state === "done") {
      if ((me.fresh || me.sawBar) && !Motion.reduced()) finish(me, job);   // the bar thickens into the button
      else renderDone(me, job);
      return;
    }
    if (job.state === "error") {
      box().innerHTML = `${head(job)}<div class="msg err">${esc(job.error || "Encode failed")}</div>${nav(me, "Back to clip")}`;
      return;
    }
    if (job.state === "cancelled") {
      box().innerHTML = `${head(job)}<div class="msg">Cancelled</div>${nav(me, "Back to clip")}`;
      return;
    }
    me.prog = job.state === "queued" ? 0 : (job.progress || 0);
    paintProgress(box(), job, "Preparing", prepHead(me, job));
    offerCancel(me);
    me.sawBar = true;                     // opened mid-encode (Recent clips): it finishes the same way
    me.timer = setTimeout(() => poll(me), 1000);
  }

  // Cancel export, under the progress while queued or encoding. The job
  // stops on the server (a running encode is killed, its staging file
  // removed) and the Clip screen reopens with this clip's settings, as
  // Adjust clip does; the Done route is replaced, so Back skips it.
  function offerCancel(me) {
    if (document.getElementById("cancelArea")) return;
    box().insertAdjacentHTML("beforeend", `<div id="cancelArea">
      <button class="btn danger" id="cancelBtn" type="button">Cancel export</button>
      <p class="note err" id="cancelErr"></p></div>`);
    const btn = document.getElementById("cancelBtn");
    btn.addEventListener("click", async () => {
      me.cancelling = true;
      clearTimeout(me.timer);
      btn.disabled = true;
      btn.innerHTML = `Cancelling${DOTS}`;
      try {
        await api(`/api/jobs/${me.jobId}`, {method: "DELETE"});
      } catch (e) {
        // 404: already gone, which is what was wanted anyway.
        if (e.status !== 404) {
          if (!alive(me)) return;
          me.cancelling = false;
          btn.disabled = false;
          btn.textContent = "Cancel export";
          document.getElementById("cancelErr").textContent = e.message;
          poll(me);
          return;
        }
      }
      if (!alive(me)) return;
      if (me.back && me.job) lastDone = {back: me.back, job: me.job};
      Nav.replace(me.back ? `#/clip/${me.back}` : "#/");
    });
  }

  // ----- Finishing: the progress bar, which already sits on the primary
  // button's line, fills the rest of the way and thickens in place into the
  // button (Share where the browser can share files, else Download); the
  // label and the rest of the screen fade in. About half a second; the
  // button is in place from the start, so Download works at once, Share
  // once the file is fetched. Reduced motion: none. -----

  function landing() {
    const share = document.getElementById("shareBtn"), dl = document.getElementById("dlBtn");
    return canShareFiles && share ? share : dl;
  }

  async function finish(me, job) {
    me.fresh = false;
    if (!box().querySelector(".progress:not(.wait)"))
      paintProgress(box(), {...job, state: "encoding", progress: me.prog || 0}, "Preparing", prepHead(me, job));
    const bar = box().querySelector(".progress"), fill = bar && bar.querySelector("i");
    if (!fill) { renderDone(me, job); return; }
    void fill.offsetWidth;             // a bar just drawn: its width counts as the start, so the fill eases
    fill.style.transition = `width ${Motion.ms("base")}ms ease-out`;
    fill.style.width = "100%";
    box().querySelector(".status").textContent = "Preparing · 100%";
    await new Promise(r => setTimeout(r, Motion.ms("base")));
    if (!alive(me)) return;
    const b = Motion.rect(bar), accent = getComputedStyle(fill).backgroundColor;
    renderDone(me, job);
    const btn = landing();
    if (!btn) return;
    let d = Motion.rect(btn);
    const bg = getComputedStyle(btn).backgroundColor;
    // Invisible but in place and tappable while the bar becomes it.
    btn.style.opacity = "0";
    Motion.fadeIn([...box().children].filter(n => !n.contains(btn) && !n.classList.contains("donehead") && n.id !== "media"));
    Motion.fadeIn([...btn.parentNode.children].filter(n => n !== btn));
    await Motion.fly([
      {o: 0, x: b.x, y: d.y + d.h / 2 - 4, w: b.w, h: 8, bg: accent, r: 4},
      {o: 1, bg, r: 10, at: () => (btn.isConnected ? (d = Motion.rect(btn)) : d)},   // the screen left mid-way: the last spot, not 0,0
    ], Motion.ms("move"));
    btn.style.opacity = "";
    if (btn.isConnected) btn.animate([{color: "transparent"}, {}], {duration: Motion.ms("quick"), easing: Motion.EASE});
  }

  // Updates the bar in place (rebuilding it would restart it), so its width
  // glides between the once-a-second polls instead of jumping.
  function paintProgress(area, job, verb, headHtml = "") {
    const bar = area.querySelector(".progress");
    if (!bar || bar.classList.contains("wait") !== (job.state === "queued")) {
      area.innerHTML = headHtml + progressHtml(job, verb);
      return;
    }
    const pct = Math.round((job.progress || 0) * 100);
    if (job.state !== "queued") {
      // Each step eases over the time since the last one, so the bar keeps
      // moving through a late poll instead of stopping and jumping.
      const i = bar.querySelector("i"), now = performance.now(), gap = bar._at ? now - bar._at : 1000;
      bar._at = now;
      i.style.transition = `width ${Math.round(Math.min(2500, Math.max(300, gap)))}ms linear`;
      i.style.width = `${pct}%`;
      bar.setAttribute("aria-valuenow", pct);
    }
    area.querySelector(".status").textContent = job.state === "queued"
      ? `${verb} · ${job.position} in queue` : `${verb} · ${pct}%${job.state === "queued" ? "" : timeLeft(bar, job.progress || 0)}`;
  }
  // Time left: once an export has run 5 s, "· about 20 s left" from how
  // fast the bar has moved since it started (the encoders' speeds differ
  // too much for a fixed guess). Rounded to 5 s (minutes from a minute up),
  // and only lowered unless the speed really changed, so it doesn't bounce
  // between polls. Nothing under 5 s left.
  function timeLeft(bar, p) {
    const now = performance.now();
    if (bar._t0 == null) { bar._t0 = now; bar._p0 = p; return ""; }
    const ran = (now - bar._t0) / 1000, moved = p - bar._p0;
    if (ran < 5 || moved <= .01 || p >= .995) return "";
    let left = (1 - p) * ran / moved;
    // The last estimate, counted down since: kept unless the new one is
    // lower, or higher by more than a third (a real slowdown).
    const held = bar._left != null ? bar._left - (now - bar._leftAt) / 1000 : null;
    if (held != null && left > held && left < held * 1.34) left = held;
    bar._left = left; bar._leftAt = now;
    if (left < 5) return "";
    return left < 60 ? ` · about ${Math.max(5, Math.round(left / 5) * 5)} s left` : ` · about ${Math.round(left / 60)} min left`;
  }

  function progressHtml(job, verb) {
    const pct = Math.round((job.progress || 0) * 100);
    const queued = job.state === "queued";
    return `<div class="progress${queued ? " wait" : ""}" role="progressbar" aria-valuemin="0" aria-valuemax="100"
              ${queued ? "" : `aria-valuenow="${pct}"`}><i style="${queued ? "" : `width:${pct}%`}"></i></div>
      <div class="status">${queued ? `${verb} · ${job.position} in queue` : `${verb} · ${pct}%`}</div>`;
  }

  // The Done screen: the clip, Share, a details card (Size with the
  // messaging-limit note and Make smaller, Text with Copy, File with
  // rename), then Download / Keep in vault, then Adjust clip / Done as quiet
  // buttons.
  // ----- the Done screen's player: the preview's taps -----
  // A tap plays or pauses (the glyph flashes), a swipe across the picture
  // scrubs (its whole width is the whole clip), the bar seeks where it's
  // tapped or dragged. The bar and times sit over the picture's foot, fading
  // out while it plays untouched; expanded, under the picture when there's room.
  const donePlayerHtml = () => `<button class="dpplay" type="button" aria-label="Play">${ICON_PLAY_BIG}</button>
    <span class="dpicon" aria-hidden="true"></span><span class="dptime" aria-hidden="true" hidden></span>
    <div class="dpbar"><div class="dptrack" role="slider" tabindex="0" aria-label="Position" aria-valuemin="0" aria-valuemax="0" aria-valuenow="0"><i></i><b></b></div><div class="dptimes"><span>0:00</span><span></span></div></div>`;
  const ICON_PLAY_BIG = `<svg viewBox="0 0 24 24" width="30" height="30" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5z" fill="currentColor"/></svg>`;
  function donePlayer(media, vid) {
    const play = media.querySelector(".dpplay"), icon = media.querySelector(".dpicon"), bar = media.querySelector(".dpbar");
    const bubble = media.querySelector(".dptime"), track = bar.querySelector(".dptrack");
    const fill = track.querySelector("i"), knob = track.querySelector("b"), [tA, tB] = bar.querySelectorAll(".dptimes span");
    const mmss = t => { t = Math.max(0, Math.floor(t || 0)); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`; };
    let played = false, fadeT = 0, want = null;          // want: a scrub's target, seeked to one at a time
    function show(t) {
      const d = vid.duration || 0, f = d ? Math.max(0, Math.min(1, t / d)) : 0;
      fill.style.width = knob.style.left = `${(f * 100).toFixed(2)}%`;
      tA.textContent = mmss(t);
      tB.textContent = d ? mmss(d) : "";
      track.setAttribute("aria-valuemax", String(Math.round(d)));
      track.setAttribute("aria-valuenow", String(Math.round(t)));
      track.setAttribute("aria-valuetext", `${mmss(t)} of ${mmss(d)}`);
    }
    // The play glyph as on the preview pane: standing while paused (the
    // first time until played; after that it fades after play-hint), gone
    // while playing; a play flashes it once. No pause flash (flashing on both
    // play and pause reads oddly). Kept in the tab order.
    function glyph() {
      const paused = vid.paused && want == null;
      clearTimeout(fadeT);
      play.classList.toggle("off", !paused);
      play.setAttribute("aria-label", vid.paused ? "Play" : "Pause");
      if (paused && played) fadeT = setTimeout(() => play.classList.add("off"), Motion.wait("play-hint"));
    }
    let ticking = false;
    const tick = () => { if (want == null) show(vid.currentTime); if (!vid.paused) requestAnimationFrame(tick); else ticking = false; };
    vid.addEventListener("play", () => {
      played = true;
      icon.innerHTML = ICON_PLAY_BIG;
      icon.classList.remove("flash"); void icon.offsetWidth; icon.classList.add("flash");
      glyph();
      if (!ticking) { ticking = true; requestAnimationFrame(tick); }
    });
    vid.addEventListener("pause", glyph);
    vid.addEventListener("ended", glyph);
    for (const ev of ["loadedmetadata", "durationchange", "timeupdate"]) vid.addEventListener(ev, () => { if (want == null) show(vid.currentTime); });
    // The clip's own first frame from the start (otherwise the box is black
    // until tapped). With only metadata loaded, a phone paints nothing (and
    // the poster, if its still fails or is slow, is black too); a seek a hair
    // past 0 makes it decode and hold the first frame.
    const firstFrame = () => { if (!played && vid.paused && !vid.currentTime) vid.currentTime = .001; };
    if (vid.readyState >= 1) firstFrame(); else vid.addEventListener("loadedmetadata", firstFrame, {once: true});
    function toggle() {
      if (vid.paused) { if (vid.ended || (vid.duration && vid.currentTime >= vid.duration - .05)) vid.currentTime = 0; vid.play().catch(() => {}); }
      else vid.pause();
    }
    // Seek to the latest wanted time, one seek at a time, so the picture keeps up with the finger.
    function seekTo(t) {
      want = Math.max(0, Math.min((vid.duration || 0) - .05, t));
      show(want);
      if (!vid.seeking) vid.currentTime = want;
    }
    vid.addEventListener("seeked", () => {
      if (want != null && Math.abs(vid.currentTime - want) > .04) vid.currentTime = want;
      else if (want != null && !g && !dragB) { want = null; show(vid.currentTime); glyph(); }
    });
    play.addEventListener("click", e => { e.stopPropagation(); toggle(); });
    // Swipe on the picture (relative, as the pane: its whole width is the whole clip), else a tap.
    let g = null;
    const at = e => ({x: e.clientX, y: e.clientY});
    vid.addEventListener("pointerdown", e => {
      if (e.button) return;
      const p = at(e);
      g = {id: e.pointerId, x0: p.x, y0: p.y, on: false};
    });
    vid.addEventListener("pointermove", e => {
      if (g && e.pointerType === "mouse" && !e.buttons) { g = null; return; }   // released off the picture
      if (!g || e.pointerId !== g.id || !vid.duration) return;
      const p = at(e), dx = p.x - g.x0, dy = p.y - g.y0;
      if (!g.on) {
        if (Math.abs(dx) < 8 || Math.abs(dx) < Math.abs(dy)) return;
        g.on = true;
        vid.setPointerCapture(e.pointerId);
        g.was = !vid.paused;
        g.t0 = vid.currentTime;
        const r = vid.getBoundingClientRect();
        g.w = r.width;
        vid.pause();
        bubble.hidden = false;
      }
      const t = g.t0 + dx / g.w * vid.duration;
      seekTo(t);
      if (!play.classList.contains("off")) { clearTimeout(fadeT); play.classList.add("off"); }   // no glyph over the frames being scrubbed
      bubble.textContent = mmss(want);
    });
    const end = (cancel) => {
      const was = g;
      g = null;
      if (!was) return;
      if (!was.on) { if (!cancel) toggle(); return; }
      bubble.hidden = true;
      if (!vid.seeking) { want = null; glyph(); }
      if (was.was) vid.play().catch(() => {});
    };
    vid.addEventListener("pointerup", e => { if (g && e.pointerId === g.id) end(false); });
    vid.addEventListener("pointercancel", () => end(true));
    // The bar: tap or drag to a spot; with the keyboard, arrows step 5 s.
    let dragB = null;
    track.addEventListener("keydown", e => {
      const k = {ArrowLeft: -5, ArrowRight: 5, ArrowDown: -5, ArrowUp: 5}[e.key];
      if (!k || !vid.duration) return;
      e.preventDefault();
      e.stopPropagation();
      vid.currentTime = Math.max(0, Math.min(vid.duration - .05, vid.currentTime + k));
    });
    const seekAt = e => {
      const r = track.getBoundingClientRect();
      const f = (e.clientX - r.left) / r.width;
      if (vid.duration) seekTo(f * vid.duration);
    };
    bar.addEventListener("pointerdown", e => {
      if (e.button) return;
      dragB = {id: e.pointerId, was: !vid.paused};
      bar.setPointerCapture(e.pointerId);
      if (dragB.was) vid.pause();
      seekAt(e);
      e.stopPropagation();
    });
    bar.addEventListener("pointermove", e => { if (dragB && dragB.id === e.pointerId) seekAt(e); });
    const barEnd = () => {
      const d = dragB;
      dragB = null;
      if (!d) return;
      if (!vid.seeking) { want = null; glyph(); }
      if (d.was) vid.play().catch(() => {});
    };
    bar.addEventListener("pointerup", barEnd);
    bar.addEventListener("pointercancel", barEnd);
    show(0);
    glyph();
    // Expanded with the screen sideways: the line kept inside the picture's
    // own width, clear of the screen's rounded corners.
    function place() {
      if (!Expand.isOn(media) || !media.classList.contains("land")) { bar.style.left = bar.style.right = ""; return; }
      const W = media.clientWidth, H = media.clientHeight, a = vid.videoWidth ? vid.videoWidth / vid.videoHeight : 16 / 9;
      const side = `${Math.max(24, (W - Math.min(W, H * a)) / 2 + 16)}px`;
      if (bar.style.left !== side) bar.style.left = bar.style.right = side;
    }
    return {toggle, place};
  }

  function renderDone(me, job) {
    const share = job.dest === "share";
    if (me.back) lastDone = {back: me.back, job};
    me.filename = job.filename;
    me.expires = job.expires;
    const keepable = share && !job.kept_job && Me.admin && !!Me.user?.limits?.vault;   // no /clips mounted: no vault
    const dl = `<a class="btn${downloaded.has(job.id) ? " kept" : canShareFiles ? "" : " primary"}" id="dlBtn"
           href="${esc(dlHref(job))}" download="${esc(dlName(job))}">${downloaded.has(job.id) ? ICO.check + "Download again" : ICO.dl + "Download"}</a>`;
    const lower = [canShareFiles ? dl : "", share && (keepable || job.kept_job) ? `<div class="keepcell" id="keepArea"></div>` : ""].filter(Boolean);
    box().innerHTML = `${head(job, expHtml(job))}
      <div id="media" class="dmedia">${job.format === "gif"
        ? `<img class="player gif" src="${esc(job.file_url)}" alt="${esc(job.title)} GIF"${
            // Its shape before it loads: otherwise the bar's landing on Download chases the box as the GIF arrives.
            job.dims ? ` width="${+job.dims[0]}" height="${+job.dims[1]}" style="aspect-ratio: ${+job.dims[0]} / ${+job.dims[1]}"` : ""}>`
        : `<video class="player" playsinline preload="metadata" disablepictureinpicture disableremoteplayback src="${esc(job.file_url)}"${
            me.back ? ` poster="${esc(stillUrl(me, job.start))}"` : ""}></video>${donePlayerHtml()}`}<button class="xpbtn" type="button" aria-label="Expand">${XP_ICON.exp}</button>${xpButtons()}</div>
      <div class="btnrow dmain">${canShareFiles
        ? `<button class="btn primary" id="shareBtn" type="button" disabled>${ICO.share}Share${DOTS}</button>` : dl}</div>
      <p class="note err" id="shareErr"></p>
      <div class="dcard">
        <div class="dr"><div class="dk">Size</div><div class="dv"><div class="dsize">${job.size ? fmtSize(job.size) : "–"}<span class="dmuted"> · ${
          esc(job.format === "gif" ? "GIF" : job.res || `${job.height}p`)} · ${esc(lenText(job))}</span></div>${sizeNote(job)}</div>${
          (job.smaller || []).length ? `<button class="dact" id="smallBtn" type="button">Make smaller</button>` : ""}</div>
        <div class="dr"><div class="dk">Text</div><div class="dv dtext">${esc(job.share_text || job.title)}</div>
          <button class="dact" id="copyBtn" type="button">${ICO.copy}Copy</button></div>
        <div class="dr"><div class="dk">Times</div><div class="dv dtext">${esc(timesText(job))}</div>
          <button class="dact" id="timesBtn" type="button" aria-label="Copy times">${ICO.copy}Copy</button></div>
        <div class="dr" id="fileRow">${fileRowHtml(job)}</div>
      </div>
      <p class="note err" id="smallErr"></p>
      ${job.folder ? `<code class="fname">in ${esc(job.folder)}/</code>` : ""}
      ${lower.length ? `<div class="btnrow dlower">${lower.join("")}</div>` : ""}
      <div id="navArea"></div>`;
    // Unkept temporary clip: Adjust clip (deletes it, back to the Clip
    // screen). Kept or vault: Clip another part (nothing to delete).
    setNav(me, job, share && !job.kept_job);
    // No playback (e.g. HEVC in a browser without it) -> the Start and End stills.
    const vid = box().querySelector("video");
    if (vid) vid.addEventListener("error", () => { if (alive(me)) stillsInstead(me, job); });
    const media = document.getElementById("media");
    // The app's own player (the browser's controls have none of the preview's
    // taps, and a second, greyed full-screen button).
    const dp = media && vid ? donePlayer(media, vid) : null;
    if (media) {
      const pic = () => media.querySelector(".player");
      media.xpOpts = {space: dp ? dp.toggle : null, tick: dp ? dp.place : null, onChange: dp ? () => requestAnimationFrame(dp.place) : null,
                      aspect: () => { const v = pic(); const w = v && (v.videoWidth || v.naturalWidth), h = v && (v.videoHeight || v.naturalHeight); return w && h ? w / h : 16 / 9; }};
    }
    wireDownload(job);
    wireCopy("copyBtn", job.share_text || job.title);
    wireCopy("timesBtn", timesText(job));
    wireRename(me, job);
    const sb = document.getElementById("smallBtn");
    if (sb) sb.addEventListener("click", () => openSmaller(me, job));
    if (canShareFiles) setupShare(me, job);
    // "Deleted in 5 h" counts down while the screen is open, then reads Expired.
    if (share && job.expires && !job.kept_job) {
      const tick = setInterval(() => {
        const ex = document.getElementById("dhExp");
        if (!alive(me) || !ex || ex.querySelector(".kept")) return clearInterval(tick);
        ex.textContent = expText(job);
      }, 30000);
    }
    if (share) {
      if (job.kept_job) watchKept(me, job.kept_job, job, true);
      else if (keepable) offerKeep(me, job);
    }
  }

  const expText = job => job.expires && job.expires * 1000 <= Date.now() ? "Expired"
    : `Deleted in ${job.expires ? fmtLeft(job.expires) : `${job.ttl_hours} h`}`;
  const expHtml = job => job.dest !== "share" || job.kept_job ? `<span class="kept">In vault</span>` : esc(expText(job));
  // Where the clip is in the title: S02E05 14:10.3–14:28.0, a movie's without the first part.
  const timesText = job => {
    const ep = /^(S\d+E)0*(\d+)/.exec(job.label || "");
    return `${ep ? `${ep[1]}${ep[2].padStart(2, "0")} ` : ""}${exactTime(job.start)}–${exactTime(job.end)}`;
  };
  const lenText = job => {
    const t = Math.max(0, (job.end || 0) - (job.start || 0));
    return t < 1 ? `0:00.${Math.min(9, Math.round(t * 10))}` : shortTime(Math.round(t));
  };

  // The messaging limits (smaller.py's table, sent with the job): no note
  // at or under the smallest, grey over it, amber over the middle one, red
  // over the largest.
  function sizeNote(job) {
    const L = [...(job.limits || [])].sort((a, b) => a.bytes - b.bytes), s = job.size;
    if (!s || L.length < 3) return "";
    const mb = b => `${+(b / 1e6).toFixed(1)} MB`;
    if (s > L[2].bytes) return `<div class="dnote red">Too large for most messaging apps (${L.slice().reverse().map(x => esc(x.name)).join(", ")})</div>`;
    if (s > L[1].bytes) return `<div class="dnote amber">Over ${esc(L[1].name)}'s ${mb(L[1].bytes)} limit · too large for ${esc(L[0].name)}</div>`;
    // MMS alone: the apps most people send with take it (a bare "Too large" reads as alarming).
    if (s > L[0].bytes) return `<div class="dnote">Too large for ${esc(L[0].name)} · ${esc(L[2].name)} and iMessage ok</div>`;
    return "";
  }

  // ----- the File row: the name a download (or Share) gives the file -----
  const extOf = f => { const m = /\.[^.]+$/.exec(f || ""); return m ? m[0] : ""; };
  const baseOf = f => (f || "").slice(0, (f || "").length - extOf(f).length);
  const cleanName = s => s.replace(/[\x00-\x1f\x7f/\\:*?"<>|]+/g, " ").replace(/\s+/g, " ").replace(/^[ .]+|[ .]+$/g, "").slice(0, 150).replace(/[ .]+$/, "");
  const noExt = (v, job) => { const e = extOf(job.filename); return e && v.toLowerCase().endsWith(e.toLowerCase()) ? v.slice(0, -e.length) : v; };
  const dlName = job => names.has(job.id) ? names.get(job.id) + extOf(job.filename) : job.filename;
  const dlHref = job => `${job.file_url}?download=1${names.has(job.id) ? `&name=${encodeURIComponent(names.get(job.id))}` : ""}`;
  function fileRowHtml(job) {
    return `<div class="dk">File</div><div class="dv"><code class="dfile">${esc(baseOf(dlName(job)))}<span class="dext">${
      esc(extOf(job.filename))}</span></code></div>
      <button class="dact icon" id="renameBtn" type="button" aria-label="Rename file">${ICO.edit}</button>`;
  }
  function wireRename(me, job) {
    const row = document.getElementById("fileRow");
    if (!row) return;
    const btn = () => document.getElementById("renameBtn");
    const view = () => { row.innerHTML = fileRowHtml(job); btn().addEventListener("click", edit); };
    function edit() {
      row.innerHTML = `<div class="dk">File</div><label class="dv dname"><input id="dName" type="text" spellcheck="false"
          autocapitalize="off" autocomplete="off" enterkeyhint="done" maxlength="150" aria-label="File name"
          value="${esc(baseOf(dlName(job)))}"><span class="dext">${esc(extOf(job.filename))}</span></label>
        <button class="dact icon ok" id="nameOk" type="button" aria-label="Save name">${ICO.check}</button>`;
      const inp = document.getElementById("dName");
      let done = false;
      const commit = keep => {
        if (done) return;
        done = true;
        if (keep) {
          const v = cleanName(noExt(inp.value.trim(), job));
          if (!v || v === baseOf(job.filename)) names.delete(job.id); else names.set(job.id, v);
          const d = document.getElementById("dlBtn");
          if (d) { d.href = dlHref(job); d.download = dlName(job); }
        }
        // The field lets go of the focus first, and is swapped for the name a
        // frame later, once the keyboard has started closing (in Firefox on
        // a phone, swapped while focused, the keyboard closes and the rows it
        // covered are never drawn again).
        if (document.activeElement === inp) inp.blur();
        requestAnimationFrame(() => { if (alive(me) && inp.isConnected) view(); });
      };
      inp.addEventListener("keydown", e => {
        if (e.key === "Enter") { e.preventDefault(); commit(true); }
        else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); commit(false); }
      });
      inp.addEventListener("blur", () => commit(true));
      const ok = document.getElementById("nameOk");
      ok.addEventListener("pointerdown", e => e.preventDefault());   // keep the field's focus until the tap lands
      ok.addEventListener("click", () => commit(true));
      inp.focus();
      inp.setSelectionRange(inp.value.length, inp.value.length);
    }
    btn().addEventListener("click", edit);
  }

  function wireDownload(job) {
    const dl = document.getElementById("dlBtn");
    dl.addEventListener("click", () => {
      downloaded.add(job.id);
      dl.classList.remove("primary");
      dl.classList.add("kept");
      dl.innerHTML = `${ICO.check}Download again`;
    });
  }

  // ----- Text: the attribution line, for pasting under the clip in a chat
  // (sharing the text with the file isn't reliable: many share targets drop it) -----
  function wireCopy(id, text) {
    const b = document.getElementById(id);
    let t = 0;
    b.addEventListener("click", async () => {
      let ok = false;
      try { await navigator.clipboard.writeText(text); ok = true; } catch {
        // No clipboard API (plain http): execCommand.
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.cssText = "position:fixed;opacity:0;top:0";
        document.body.appendChild(ta);
        ta.select();
        ta.setSelectionRange(0, text.length);   // iOS Safari doesn't select a read-only field otherwise
        try { ok = document.execCommand("copy"); } catch { ok = false; }
        ta.remove();
      }
      if (!b.isConnected) return;
      b.classList.toggle("ok", ok);
      b.innerHTML = ok ? `${ICO.check}Copied` : "Copy failed";
      clearTimeout(t);
      t = setTimeout(() => { if (b.isConnected) { b.classList.remove("ok"); b.innerHTML = `${ICO.copy}Copy`; } }, 2500);
    });
  }

  // ----- Make smaller: the clip again under a messaging limit (smaller.py).
  // A picker-style sheet; a pick queues the new copy and opens its Done
  // screen in this one's place. The old copy goes once the new one is done. -----
  let sdlg = null;
  function openSmaller(me, job) {
    if (!sdlg) {
      sdlg = document.createElement("dialog");
      sdlg.className = "tpsheet msheet";
      sdlg.setAttribute("aria-labelledby", "msTitle");
      document.body.appendChild(sdlg);
    }
    if (sdlg.open) return;
    const mb = b => `${+(b / 1e6).toFixed(1)} MB`;
    sdlg.innerHTML = `<div class="tp-head"><b class="tp-title" id="msTitle">Make smaller</b><button type="button" class="tp-close" aria-label="Close">✕</button></div>
      <div class="tp-list">${job.smaller.map(o => `<button type="button" class="tp-row ms-row" data-t="${o.target}"${o.fits ? "" : " disabled"}>
        <span class="tp-main">Under ${mb(o.target)}</span>${o.fits ? `<span class="ms-est">about ${mb(o.est)}</span>` : ""}
        <span class="tp-note">${esc(o.name)} · ${o.fits ? `${o.height}p` : "too long to fit"}</span></button>`).join("")}</div>
      <p class="tp-hint">${job.kept_job || document.querySelector("#keepArea .btn.kept") ? "A new temporary copy is exported. The vault copy stays." : "A new copy is exported; this one is deleted."}</p>`;
    let step = null, shut = false;
    const close = then => {
      if (shut) return;
      shut = true;
      if (sdlg.open) sdlg.close();
      if (step) step.close(then); else if (then) then();
    };
    sdlg.onclick = e => {
      if (e.target === sdlg) {
        const r = sdlg.getBoundingClientRect();
        if (e.clientY < r.top || e.clientY > r.bottom || e.clientX < r.left || e.clientX > r.right) close();
        return;
      }
      if (e.target.closest(".tp-close")) return close();
      const row = e.target.closest(".ms-row");
      if (row && !row.disabled) { const t = +row.dataset.t; close(() => makeSmaller(me, job, t)); }
    };
    sdlg.oncancel = e => { e.preventDefault(); close(); };
    sdlg.onkeydown = e => { if (e.key === "Escape") e.stopPropagation(); };
    if (!sdlg._swipe) {
      sdlg._swipe = true;
      sheetSwipe(sdlg, {head: ".tp-head", scroller: () => sdlg.querySelector(".tp-list"), close: () => sdlg._close && sdlg._close()});
    }
    sdlg._close = () => close();
    sdlg.showModal();
    step = SheetStep.open(() => { shut = true; if (sdlg.open) sdlg.close(); });
    const first = sdlg.querySelector(".ms-row:not(:disabled)");
    if (first) first.focus({preventScroll: true});
    if (!Motion.reduced())
      sdlg.animate([{transform: "translateY(24px)", opacity: 0}, {transform: "none", opacity: 1}],
                   {duration: Motion.ms("base"), easing: Motion.EASE});
  }

  async function makeSmaller(me, job, target) {
    const b = document.getElementById("smallBtn"), err = document.getElementById("smallErr");
    if (!alive(me) || !b) return;
    b.disabled = true;
    b.innerHTML = `Starting${DOTS}`;
    err.textContent = "";
    try {
      const v = await api(`/api/jobs/${job.id}/smaller`, {method: "POST", body: JSON.stringify({target})});
      if (!alive(me)) return;
      if (names.has(job.id)) names.set(v.id, names.get(job.id));   // a typed name carries over
      Nav.replace(`#/done/${v.id}${me.back ? `/${me.back}` : ""}`);
    } catch (e) {
      if (!alive(me)) return;
      b.disabled = false;
      b.textContent = "Make smaller";
      err.textContent = e.message;
    }
  }

  async function stillsInstead(me, job) {
    const media = document.getElementById("media");
    if (Expand.isOn(media)) Expand.close();
    if (!me.back) {
      media.innerHTML = `<div class="msg">This browser can't play the clip. Use Download.</div>`;
      return;
    }
    const url = t => stillUrl(me, t);
    media.innerHTML = `<div class="msg">Can't play here; Start and End shown instead${DOTS}</div>`;
    const [s, e] = await Promise.allSettled([loadStill(url(job.start)), loadStill(url(Math.max(job.start, job.end - 1)))]);
    if (!alive(me)) return;
    media.innerHTML = `<p class="note">Can't play here; Start and End shown instead.</p>
      <div class="stills" style="margin-top:8px">${stillFig(s, "Start", job.start)}${stillFig(e, "End", job.end)}</div>`;
  }

  // A still of the source at t, from the Done route's tail (row, now or lib).
  function stillUrl(me, t) {
    const [kind, a, b] = (me.back || "").split("?")[0].split("/");      // without ?from=…
    const p = kind === "now" ? {session_key: decodeURIComponent(a)}
      : kind === "lib" ? {library_key: a} : {row_id: a, rating_key: b};
    return `/api/still?${new URLSearchParams({t, ...p})}`;
  }

  // While preparing: the Start frame, dimmed, where the clip will play, so
  // the screen doesn't move when it's done; the bar sits where Share lands.
  // A still that fails to load (e.g. while a file's unreadable audio has the
  // server's ffmpeg hung) becomes the plain dark pane, not the browser's
  // broken-image icon on a collapsed box.
  const prepHead = (me, job) => `${head(job)}<div id="media" class="prep">${me.back
    ? `<img class="player" src="${esc(stillUrl(me, job.start))}" alt="" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'player'}))">`
    : `<div class="player"></div>`}${job.format === "gif" ? "" : `<div class="dpbar-ph"></div>`}</div>`;   // the player's bar row, so Share lands where it will be

  // The file is fetched ahead of the tap: sharing has to start straight from
  // the tap, and a download in between can outlast the browser's allowance.
  // How long that takes goes to Usage (Share can sit on its dots for ~15 s):
  // the first byte's wait (server busy) apart from the rest (a slow
  // connection).
  function setupShare(me, job) {
    const btn = document.getElementById("shareBtn"), err = document.getElementById("shareErr");
    const t0 = performance.now(), fmt = job.format === "gif" ? "gif" : "video";
    const type = job.format === "gif" ? "image/gif" : "video/mp4";
    let first = null, logged = false;
    const took = props => {                 // once: a later failure (canShare) isn't a second download
      if (logged) return;
      logged = true;
      Track.push("share_file", fmt, Math.round(performance.now() - t0) / 1000,
                 {first: first == null ? null : Math.round(first) / 1000, ...props});
    };
    me.shareAbort = new AbortController();
    fetch(job.file_url, {credentials: "same-origin", signal: me.shareAbort.signal})
      .then(r => { first = performance.now() - t0; if (!r.ok) throw new Error(`Server error ${r.status}`); return r.blob(); })
      .then(blob => {
        took({bytes: blob.size});
        if (!alive(me)) return;
        const file = new File([blob], job.filename, {type});
        if (!navigator.canShare({files: [file]})) { btn.remove(); return; }   // e.g. too large to share
        me.file = file;
        btn.disabled = false;
        btn.innerHTML = `${ICO.share}Share`;
      })
      .catch(e => { if (e.name === "AbortError") return; took({failed: true}); if (alive(me)) { btn.innerHTML = `${ICO.share}Share`; err.textContent = `Share unavailable: ${e.message}`; } });
    btn.addEventListener("click", async () => {
      err.textContent = "";
      // The File row's name, if one was typed (the bytes are the same).
      const file = me.file.name === dlName(job) ? me.file : new File([me.file], dlName(job), {type});
      try { await navigator.share({files: [file], title: job.share_text || job.title}); }
      catch (e) { if (e.name !== "AbortError" && alive(me)) err.textContent = e.message; }
    });
  }

  // Keep in vault, for share-only clips. Adjust clip is held while
  // the keep runs, and becomes Clip another part once it's kept.
  function offerKeep(me, job) {
    const area = document.getElementById("keepArea");
    if (!area) return;
    area.innerHTML = `<button class="btn" id="keepBtn" type="button">${ICO.vault}Keep in vault</button>
      <p class="note err" id="keepErr"></p>`;
    const btn = document.getElementById("keepBtn");
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.innerHTML = `Keeping${DOTS}`;
      setNav(me, job, true, true);
      try {
        const v = await api(`/api/jobs/${job.id}/keep`, {method: "POST"});
        if (!alive(me)) return;
        showKept(me, v, job, false);
      } catch (e) {
        if (!alive(me)) return;
        btn.disabled = false;
        btn.innerHTML = `${ICO.vault}Keep in vault`;
        setNav(me, job, true);
        document.getElementById("keepErr").textContent = e.message;
      }
    });
  }

  // The quiet buttons at the bottom. adjust: Adjust clip (an unkept
  // temporary clip) instead of Clip another part; held: Adjust clip
  // disabled (a keep is running).
  function setNav(me, job, adjust, held = false) {
    const area = document.getElementById("navArea");
    if (!area) return;
    const again = me.back ? (adjust
      ? `<button class="btn quiet" id="adjBtn" type="button"${held ? " disabled" : ""}>Adjust clip</button>`
      : `<a class="btn quiet" href="#/clip/${me.back}">Clip another part</a>`) : "";
    area.innerHTML = `<div class="btnrow dquiet">${again}<a class="btn quiet" href="#/">Done</a></div>
      <p class="note err" id="adjErr"></p>`;
    const adj = document.getElementById("adjBtn");
    if (adj) adj.addEventListener("click", () => adjust_(me, job));
  }

  // Adjust clip: no confirm. The Clip screen opens with the same range and
  // options; the clip itself stays until the adjusted one is exported, which
  // then replaces it (deleted on the tap, Adjust clip, Reset, Back would lose
  // the clip with nothing made in its place). Back from the Clip screen
  // returns here.
  function adjust_(me, job) {
    setAdjusting({back: me.back, id: job.id, rk: job.rating_key});
    location.hash = `#/clip/${me.back}`;
  }

  // A copy is done at once; a re-encode (different vault codec) is a job to
  // follow. Adjust clip becomes Clip another part only once it's kept; a
  // failed keep puts Keep in vault back with the reason under it (switching
  // the nav while the keep still runs would leave no way to try again after
  // a failure). recorded: the keep was already on the clip when this screen
  // opened.
  function showKept(me, v, job, recorded) {
    const area = document.getElementById("keepArea");
    if (!area) return;
    if (v.state === "done") {
      area.innerHTML = keptHtml(v);
      const ex = document.getElementById("dhExp");
      if (ex) ex.innerHTML = `<span class="kept">In vault</span>`;
      setNav(me, job, false);
    } else if (v.state === "error" || v.state === "cancelled") {
      keepFailed(me, job, v.state === "error" ? `Keep in vault failed: ${v.error}` : "Keep in vault was cancelled.");
    } else {
      paintProgress(area, v, "Keeping");
      // Once per keep: rebuilt on every poll, a tap on Done could land
      // between the old buttons and the new.
      if (me.keepNav !== v.id) { me.keepNav = v.id; setNav(me, job, true, true); }
      me.keepTimer = setTimeout(() => watchKept(me, v.id, job, recorded), 1000);
    }
  }

  function keepFailed(me, job, why) {
    offerKeep(me, job);
    setNav(me, job, true);
    const err = document.getElementById("keepErr");
    if (err) err.textContent = why;
    const ex = document.getElementById("dhExp");
    if (ex && ex.querySelector(".kept")) ex.textContent = expText(job);
  }

  // Done state: the button stays, green. The vault's own name and folder
  // show only when a clash made it _2 (the header already says In vault).
  function keptHtml(v) {
    const clash = v && v.folder && cur && v.filename !== cur.filename && /_\d+\.[^.]+$/.test(v.filename);
    return `<button class="btn kept" type="button" disabled>${ICO.check}In vault</button>
      ${clash ? `<code class="fname kept-path">${esc(`${v.folder}/${v.filename}`)}</code>` : ""}`;
  }

  // A status request that fails isn't "kept": a network blip or
  // a server error asks again in 3 s; only a keep that was already on the
  // clip when this screen opened and is now unknown (its record pruned after
  // a day) is in the vault. One started here and unknown was lost to a
  // restart: Keep in vault comes back.
  function watchKept(me, id, job, recorded) {
    api(`/api/jobs/${id}`)
      .then(v => { if (alive(me)) showKept(me, v, job, recorded); })
      .catch(e => {
        if (!alive(me)) return;
        const area = document.getElementById("keepArea");
        if (e && e.status === 404) {
          if (recorded && area) area.innerHTML = keptHtml(null);
          else keepFailed(me, job, "Keep in vault stopped: the server restarted.");
        } else {
          me.keepTimer = setTimeout(() => watchKept(me, id, job, recorded), 3000);
        }
      });
  }

  return {show};
})();

// ---------- Show screen ----------
// A show from library search: season chips on top (opening on the season
// the viewer is up to), that season's episodes below. An episode opens its
// Clip screen; Back from there returns here, on the same season.

export {
  Done, doneOrigin, lastDone
};
