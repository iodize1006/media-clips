// Media Clips: Start-up: routes, Back handling, the exit guard. The page loads this file; it pulls in the rest.
// Each file's first import (marked "load order") is the file before it, so the files run in one fixed order.

/* Media Clips page: History, Clip and Done screens on one page, hash-routed.
     #/                          History
     #/clip/row/ROW/RATING_KEY   Clip screen for a history row
     #/clip/now/SESSION_KEY      Clip screen for a playing/paused session
     #/done/JOB[/row/…|/now/…]   Done screen: progress, then the clip;
                                 the tail says which Clip screen "Clip another part" returns to */

import {SettingsScreen} from "./settings.js";   // load order
import {$app} from "./core.js";
import {Track} from "./usage.js";
import {Me, SignIn} from "./account.js";
import {DevPanel} from "./devpanel.js";
import {Motion} from "./shared.js";
import {History} from "./history.js";
import {Clip} from "./clip/clip.js";
import {Quick} from "./quick.js";
import {Done} from "./done.js";
import {Show} from "./show.js";

// Every page file has loaded and run: index.html's load-failure message
// stays away, however long the first screen's data takes (a slow first
// answer would otherwise show it on a healthy start).
window.__booted = true;

// from = the previous route; arriving at a Clip screen from a Done screen
// restores the clip just saved (Clip another part, or Back).
const routes = [
  [/^#?\/?$/, () => History.show()],
  [/^#\/settings$/, () => SettingsScreen.show()],
  [/^#\/clip\/row\/(\d+)\/(\d+)$/, (m, from) => Clip.show({row_id: m[1], rating_key: m[2]}, from.startsWith("#/done/"))],
  // ?at=S-E: Quick clip's lines (padded as lines are, Find); ?range=S-E: its frames (exact times, Refine).
  // &rk=N: the item Quick clip showed.
  [/^#\/clip\/now\/([^/?]+)(?:\?(at|range)=([\d.]+)-([\d.]+)(?:&rk=(\d+))?)?$/, (m, from) => Clip.show(
    {session_key: decodeURIComponent(m[1]), ...(m[2] ? {at: {start: Number(m[3]), end: Number(m[4]), exact: m[2] === "range"}, quick: true} : {}),
     ...(m[5] ? {expect_rk: m[5]} : {})},
    from.startsWith("#/done/"))],
  [/^#\/quick\/([^/]+)$/, m => Quick.show(decodeURIComponent(m[1]))],
  // ?at=S-E: a search line set as the clip. ?from=search: Back reads ‹ Search.
  // ?range=S-E: exact times; &quick=1: from Quick clip on a session that moved on;
  // ?again=1: Clip another part / Adjust clip from a clip of a session that moved on.
  [/^#\/clip\/lib\/(\d+)(?:\?([^#]*))?$/, (m, from) => {
    const q = new URLSearchParams(m[2] || "");
    const exact = (q.get("range") || "").match(/^([\d.]+)-([\d.]+)$/);
    const at = exact || (q.get("at") || "").match(/^([\d.]+)-([\d.]+)$/);
    const nb = k => (q.get(k) != null && q.get(k) !== "" && Number.isFinite(Number(q.get(k))) ? Number(q.get(k)) : null);
    // &audio=N: a search result's version (its pill): the voices it opens in.
    return Clip.show({library_key: m[1],
                      ...(at ? {at: {start: Number(at[1]), end: Number(at[2]), pe: nb("pe"), ns: nb("ns"),
                                     ...(exact ? {exact: true} : {})}} : {}),
                      ...(q.get("quick") === "1" ? {quick: true} : {}),
                      ...(nb("audio") != null ? {audio: nb("audio")} : {}),
                      ...(q.get("from") === "search" ? {fromSearch: true} : {}),
                      ...(q.get("from") === "history" ? {fromHistory: true} : {}),
                      ...(q.get("from") === "admin" ? {fromAdmin: true} : {}), prev: from},
                     from.startsWith("#/done/") || q.get("again") === "1");
  }],
  [/^#\/show\/(\d+)(?:\/(\d+))?(?:\?([^#]*))?$/, m => Show.show(m[1], m[2] != null ? Number(m[2]) : null,
    new URLSearchParams(m[3] || "").get("from") === "search")],
  [/^#\/done\/([0-9a-f]+)(?:\/(.+))?$/, (m, from) => Done.show(m[1], m[2] || null, from)],
];
let leave = null, lastHash = "";
const setLeave = f => { leave = f; }, setLastHash = h => { lastHash = h; };   // for Sign in

// ---------- Back navigation ----------
// The app's own Back links go back in the browser's history rather than
// adding a step, so the phone's Back button walks the same way and History
// is the bottom of it: Back from History leaves the app instead of reopening
// screens visited earlier. Each history entry carries its depth (state.navD);
// the hashes by depth are kept for this tab (sessionStorage).
const Nav = (() => {
  // The browser doesn't put scroll positions back on Back: History restores
  // its own once it's drawn. Left to the browser, the page jumps to
  // History's old spot before the Clip screen is measured for the way back,
  // so the carried parts start that far above the screen.
  try { history.scrollRestoration = "manual"; } catch { /* old browser */ }
  const KEY = "navStack";
  let stack = [], depth = -1, replacing = null, toRoot = false, going = false, ua = 0;
  try { const v = JSON.parse(sessionStorage.getItem(KEY) || "[]"); if (Array.isArray(v)) stack = v.filter(x => typeof x === "string"); } catch { /* none */ }
  const save = () => { try { sessionStorage.setItem(KEY, JSON.stringify(stack)); } catch { /* private window */ } };
  const here = () => location.hash || "#/";
  // Every arrival (router): which entry this is. Returns true when it sends
  // the app on elsewhere at once (to History at the bottom), so the router
  // draws nothing for this one.
  function arrive(h) {
    const s = history.state || {};
    going = false;
    if (replacing === h) { if (depth < 0) depth = 0; }                    // the app's own replace: same step
    else if (Number.isInteger(s.navD) && s.navD >= 0 && (stack[s.navD] === h || depth < 0)) depth = s.navD;   // Back / Forward / reload
    else if (depth >= 0 && stack[depth] === h && !Number.isInteger(s.navD)) { /* an entry of the app's without its mark: same step */ }
    else { depth += 1; stack.length = depth; }                            // a new step
    replacing = null;
    stack[depth] = h;
    save();
    try { history.replaceState({...s, navD: depth}, ""); } catch { /* ignore */ }
    if (toRoot) {
      toRoot = false;
      if (depth === 0 && h !== "#/") { replace("#/"); return true; }
    }
    return false;
  }
  // Back to an entry with the same address (the dialogue search sheet's
  // own step): popstate without a hashchange.
  addEventListener("popstate", e => {
    // Android's back gesture: Chrome may already have shown the screen
    // underneath sliding in (its own preview of the page behind). Then the
    // app's way-back motion would play the same move a second time, so the
    // screen just draws. Read by the leaving screen this turn.
    ua = e.hasUAVisualTransition === true ? performance.now() : 0;
    const s = history.state || {};
    if (Number.isInteger(s.navD) && stack[s.navD] === here()) { depth = s.navD; going = false; }
  });
  function replace(h) {
    if (here() === h) return;
    replacing = h;
    location.replace(h);
  }
  // A step of the same screen (the dialogue search sheet), so Android Back
  // closes it and the steps stay counted.
  function pushSame(state) {
    history.pushState({...state, navD: depth + 1}, "");
    depth += 1;
    stack.length = depth;
    stack[depth] = here();
    save();
  }
  // Up to a screen (a Back link, Done): back to its own entry when it's
  // behind this one, else this entry becomes it. History with no History
  // entry behind (opened on a link): back to the first entry, made History
  // there before its own screen is drawn. One at a time: a second tap before
  // the first lands does nothing.
  function up(h) {
    if (going) return;
    for (let k = depth - 1; k >= 0; k--) {
      if (stack[k] === h && stack[k] !== stack[k + 1]) { going = true; history.go(k - depth); setTimeout(() => { going = false; }, 1500); return; }
    }
    if (h === "#/" && depth > 0) { going = true; toRoot = true; history.go(-depth); setTimeout(() => { going = false; toRoot = false; }, 1500); return; }
    replace(h);
  }
  return {arrive, replace, up, pushSame, get depth() { return depth; },
          // The entry behind this one ("" at the bottom): Settings' way back.
          get prev() { return depth > 0 ? stack[depth - 1] || "" : ""; },
          // The browser animated this Back itself (see popstate above).
          // Only for the Back that just happened (a gesture closing the
          // search sheet has no screen change to clear it).
          get browserAnimated() { return !!ua && performance.now() - ua < 1000; }, settled() { ua = 0; }};
})();
// A Back link or a link to History: up, not a new step.
document.addEventListener("click", e => {
  // ‹ Admin (a report opened from /admin): back to the page it
  // came from when that's /admin, so its scroll and open cards stay; else load it.
  const ad = e.target.closest && e.target.closest(".topnav a[data-back-admin]");
  if (ad && e.button === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
    let from = "";
    try { from = new URL(document.referrer).pathname; } catch { /* none */ }
    if (from === "/admin" && history.length > 1) { e.preventDefault(); history.back(); }
    return;
  }
  const a = e.target.closest && e.target.closest('.topnav a.back, a[data-up], #app a.btn[href="#/"]');
  if (!a || e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
  const h = a.getAttribute("href");
  if (!h || !h.startsWith("#/")) return;
  e.preventDefault();
  Nav.up(h);
});

// ---------- Long press: no menu ----------
// After a touch long press, the browser's menu (Save image, Copy, Share)
// is off except on fields and the Done screen's text rows (app.css: the
// same places that stay selectable). Chrome on Android has no CSS switch
// for its image menu, which buzzes on every long press. A mouse's right
// click is left alone.
let lastPointer = "mouse";
addEventListener("pointerdown", e => { lastPointer = e.pointerType; }, {capture: true, passive: true});
addEventListener("contextmenu", e => {
  if (lastPointer === "mouse") return;
  if (e.target.closest && e.target.closest("input, textarea, [contenteditable], .dtext, .dfile, .fname")) return;
  e.preventDefault();
}, true);

// ---------- Back again to exit ----------
// In the installed app, Back from History closes it, which is easy to do
// by accident after backing out of a few screens. So History at the bottom
// gets one more entry of its own on top: the first Back lands under it and
// says "Press Back again to exit"; a second Back within that time closes
// the app. After the note goes, the extra entry is put back.
// In a browser tab Back just leaves the site, so nothing changes there.
// Chrome skips entries a page added before it was ever touched, so right
// after opening, before any tap, Back still closes the app at once.
const ExitGuard = (() => {
  const SHOW = 2000;
  const installed = () => ["standalone", "fullscreen", "minimal-ui"].some(m => matchMedia(`(display-mode: ${m})`).matches)
    || navigator.standalone === true;
  let armed = false, want = false, timer = null, note = null;
  const bottom = () => Nav.depth === 0 && (location.hash || "#/") === "#/";
  // History drawn at the bottom of the app's steps. Chrome lets Back skip an
  // entry a page added without a tap (and Back isn't one), so the entry
  // goes in on the next touch or key press rather than straight away.
  function arm() {
    if ((history.state || {}).exitGuard) { armed = true; want = false; return; }   // already on it (a reload, Back to it)
    want = installed() && bottom();
  }
  const onTouch = () => {
    if (!want || !installed() || !bottom() || (history.state || {}).exitGuard) return;
    want = false;
    Nav.pushSame({exitGuard: true});
    armed = true;
  };
  addEventListener("pointerdown", onTouch, true);
  addEventListener("keydown", onTouch, true);
  function hideNote() {
    const n = note;
    note = null;
    if (!n) return;
    if (Motion.reduced()) { n.remove(); return; }
    n.animate([{opacity: 1}, {opacity: 0}], {duration: Motion.ms("base"), easing: Motion.EASE, fill: "forwards"})
      .finished.then(() => n.remove(), () => n.remove());
  }
  // After Nav's own listener (registered first), so its depth is current.
  addEventListener("popstate", () => {
    const top = bottom() && lastHash === "#/";
    if (!armed || !top) return;
    armed = false;
    clearTimeout(timer);
    if (!note) {
      note = document.createElement("div");
      note.className = "exit-note";
      note.setAttribute("role", "status");
      note.textContent = "Press Back again to exit";
      document.body.appendChild(note);
      if (!Motion.reduced()) note.animate([{opacity: 0}, {opacity: 1}], {duration: Motion.ms("base"), easing: Motion.EASE});
    }
    timer = setTimeout(() => {
      hideNote();
      if (bottom()) arm();
    }, SHOW);
  });
  // Anywhere else: the note goes (a tap on a row during it, say).
  addEventListener("hashchange", () => { clearTimeout(timer); hideNote(); });
  return {arm};
})();

// Every screen change: the new screen fades in, nothing flies between
// screens. Not on the first draw, not when the browser already animated a
// Back gesture, not with reduced motion.
function screenIn(from) {
  if (!from || Nav.browserAnimated || Motion.reduced()) return;
  const kind = h => (h.match(/^#\/([a-z]+)(?:\/(\d+))?/) || []).slice(1, 3).join("/");
  if (from.startsWith("#/show/") && kind(from) === kind(location.hash)) return;   // a season chip: the same Show screen
  $app.animate([{opacity: 0}, {opacity: 1}], {duration: Motion.ms("base"), easing: Motion.EASE});
}

function route() {
  if (leave) { leave(); leave = null; }
  const h = location.hash || "#/";
  if (Nav.arrive(h)) return;          // on its way to History at the bottom: nothing to draw here
  if (h === "#/") ExitGuard.arm();
  Track.enter(h.split(/[/?]/)[1] || "history");      // #/clip/row/… -> clip; #/ -> history
  const from = lastHash;
  lastHash = h;
  for (const [re, fn] of routes) {
    const m = h.match(re);
    if (m) {
      window.scrollTo(0, 0);           // History restores its own scroll spot
      leave = fn(m, from) || null;
      screenIn(from);
      return;
    }
  }
  Nav.replace("#/");
}
window.addEventListener("hashchange", () => { if (!SignIn.up) route(); Nav.settled(); });
Me.load().then(ok => { if (ok && !SignIn.up) { route(); DevPanel.restore(); } });

export {
  ExitGuard, leave, Nav, route, setLastHash, setLeave
};
