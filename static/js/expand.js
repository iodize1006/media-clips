// Media Clips: Expand view: the preview pane or the Done clip filling the screen.

import {SheetStep} from "./core.js";   // load order

const XP_ICON = {
  exp: `<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  col: `<svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
};
const xpButtons = () => `<button class="xpc" type="button" aria-label="Collapse">${XP_ICON.col}</button>`;
// Expand view: the preview pane or the Done screen's clip fills the screen,
// with the app's own taps and swipes. On a phone it is the browser's real
// full screen with the screen locked sideways by the phone itself (a page
// may only lock orientation in full screen), so the phone does the turning,
// rotation lock or not. The browser's "… is full screen" notice covers the
// player and a page can't hide it. Turning a layer with CSS instead would
// avoid it, but Chrome on Android tears the video inside a turned layer, so
// the notice is accepted. Anywhere full screen or the lock isn't to be had
// (iPhone, desktops, tablets), it's a layer inside the app, upright.
// Collapse, Back or Escape return. One at a time.
const Expand = (() => {
  let cur = null;          // {box, hold, step, opts, raf, fs}
  // A phone: a touch screen at most 600 px on its short side.
  const phone = () => (matchMedia("(pointer: coarse)").matches || !matchMedia("(hover: hover)").matches)
    && Math.min(innerWidth, innerHeight) <= 600;
  const land = () => innerWidth > innerHeight && innerHeight <= 600;     // short and wide: a phone held (or locked) sideways
  function relay() {
    if (!cur || !cur.layered) return;
    cur.box.classList.toggle("land", land());
    if (cur.opts.onChange) cur.opts.onChange(true);
  }
  // The box laid out as the expand view (the holder keeps its room in the page).
  function layer(me) {
    if (me.layered) return;
    me.layered = true;
    const {box, hold} = me;
    hold.style.height = `${box.offsetHeight}px`;
    const cs = getComputedStyle(box);
    hold.style.margin = `${cs.marginTop} 0 ${cs.marginBottom}`;
    box.after(hold);
    box.classList.add("xp");
    document.documentElement.classList.add("xpon");
    relay();
  }
  function open(box, opts = {}) {
    if (cur) { if (cur.box === box) return; drop(); }
    const hold = document.createElement("div");
    hold.className = "xphold";
    const me = cur = {box, hold, opts, fs: false, layered: false};
    // One history entry: Back leaves it at once.
    me.step = SheetStep.open(() => { if (cur === me) finish(); });
    addEventListener("resize", relay);
    document.addEventListener("fullscreenchange", onFs);
    // The phone's own full screen, then its own turn to landscape when the
    // picture is wider than tall. Either refused: the layer in the app.
    // The layout switches only once the browser is in full screen (drawn a
    // frame before, the layer flashes over the screen the phone then freezes
    // for its turn).
    if (phone() && box.requestFullscreen) {
      const a = (opts.aspect && opts.aspect()) || 16 / 9;
      box.requestFullscreen({navigationUI: "hide"}).then(() => {
        if (cur !== me) { if (document.fullscreenElement === box) document.exitFullscreen().catch(() => {}); return; }
        me.fs = true;
        layer(me);
        if (a > 1 && screen.orientation && screen.orientation.lock) screen.orientation.lock("landscape").catch(() => {});
      }).catch(() => { if (cur === me) layer(me); });
    } else layer(me);
    const c = box.querySelector(":scope > .xpc");
    if (c) c.focus({preventScroll: true});
    // In the tap itself (iOS allows sound only there). The box's own button
    // listeners never run: the click is stopped at the document above.
    if (opts.onOpen) opts.onOpen();
    const tick = () => {
      if (cur !== me) return;
      if (!box.isConnected) { drop(); return; }
      if (opts.tick) opts.tick(me.box);
      me.raf = requestAnimationFrame(tick);
    };
    me.raf = requestAnimationFrame(tick);
  }
  // Full screen left from outside (Android's Back or its swipe, Escape): collapse.
  function onFs() {
    if (cur && cur.fs && document.fullscreenElement !== cur.box) close();
  }
  // Visual undo only; the history step is the caller's business.
  function finish() {
    const me = cur;
    if (!me) return;
    cur = null;
    removeEventListener("resize", relay);
    document.removeEventListener("fullscreenchange", onFs);
    cancelAnimationFrame(me.raf);
    const undo = () => {
      try { if (me.fs && screen.orientation && screen.orientation.unlock) screen.orientation.unlock(); } catch { /* not locked */ }
      me.box.classList.remove("xp", "land");
      me.hold.remove();
      document.documentElement.classList.remove("xpon");
      if (me.opts.onChange) me.opts.onChange(false);
      const b = me.box.querySelector(":scope > .xpbtn");
      if (b && me.box.isConnected && !b.hidden) b.focus({preventScroll: true});
    };
    // Out of the browser's full screen first, then the box back in the page
    // (undone first, the box sits small in the full screen's black for a
    // frame). The lock goes with full screen.
    if (document.fullscreenElement === me.box) document.exitFullscreen().then(undo, undo);
    else undo();
  }
  function close() {
    const me = cur;
    if (!me) return;
    finish();
    me.step.close();
  }
  // The box went away (screen redrawn): forget it without stepping back.
  function drop() {
    const me = cur;
    if (!me) return;
    me.step.drop();
    finish();
  }
  // Escape collapses; while expanded, keys never reach the screen underneath
  // (arrow keys would move Start / End under the layer). Space plays or pauses.
  addEventListener("keydown", e => {
    if (!cur) return;
    if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); close(); return; }
    if (e.key === " " && cur.opts.space) { e.preventDefault(); e.stopImmediatePropagation(); cur.opts.space(); return; }
    if (e.target instanceof Element && cur.box.contains(e.target) && e.target.matches("button, video, [role=slider]")) return;
    if (/^(Arrow|Page|Home$|End$|Tab$| $)/.test(e.key)) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);
  // The buttons of any expandable box (event delegation: boxes are redrawn).
  document.addEventListener("click", e => {
    const b = e.target.closest(".xpbtn, .xpc");
    if (!b) return;
    const box = b.parentElement;
    e.stopPropagation();
    if (b.classList.contains("xpbtn")) { if (box.xpOpts) open(box, box.xpOpts); }
    else if (cur && cur.box === box) close();
  }, true);
  return {open, close, drop, isOn: box => !!cur && cur.box === box};
})();

export {
  Expand, XP_ICON, xpButtons
};
