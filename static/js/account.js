// Media Clips: Who is signed in, Sign in with Plex, and the avatar button.

import {Track} from "./usage.js";   // load order
import {$app, esc} from "./core.js";
import {api, heading, Settings} from "./util.js";
import {DevPanel} from "./devpanel.js";
import {leave, route, setLastHash, setLeave} from "./main.js";

// Who is signed in: {id, username, thumb, admin}.
// The gear's Default resolution: ≤720p unless changed, so a bigger file is
// always a choice; held to what the account may export.
const RES_H = [480, 720, 1080, 2160];
function resPref() {
  const want = Number(Settings.get("resDefault")) || 720;
  const cap = (Me.user && Me.user.limits && Me.user.limits.max_height) || 2160;
  return RES_H.filter(h => h <= Math.min(want, cap)).pop() || 480;
}

const Me = {
  user: null,
  get admin() { return this.user?.admin === true; },
  // false = not signed in (the sign-in screen is up). Asked of
  // /api/auth/me, which answers 200 signed out too: a 401 on every load of
  // the sign-in screen is what a proxy's fail2ban counts as failed sign-ins.
  async load() {
    try {
      const r = await api("/api/auth/me");
      if (r.signed_in === false) { SignIn.show(); return false; }
      this.user = r;
      return true;
    } catch (e) {
      // Plain HTTP from outside the server's network: the sign-in screen says why.
      if (e.body && e.body.code === "https_needed") { SignIn.show(); return false; }
      return true;
    }
  },
};

// Sign in with Plex. A PIN is made as the screen opens, so a tap can open
// Plex's sign-in straight away. The tap opens it as a window this page keeps
// hold of (as Seerr does; opened by the tap itself, so popup blockers allow
// it), and closes it once the server says signed in, or the PIN fails
// (a plain link opens a tab that the user has to close). A browser that
// refuses the window gets the plain link instead.
// After approval Plex also sends that window to /signed-in.html, which
// closes itself where it can and otherwise says "Signed in" with a way back.
// The page asks the server about once a second until Plex has approved it.
const SignIn = (() => {
  let up = false, timer = null, url = null, made = 0, polling = false, win = null, lastId = null;
  const closeWin = () => { try { if (win && !win.closed) win.close(); } catch {} win = null; };

  function show(error) {
    if (up) { if (error) msg(error, true); return; }
    up = true;
    if (Me.user) lastId = Me.user.id;     // a session that ran out: the same person usually signs back in
    if (typeof leave === "function") { try { leave(); } catch {} }
    setLeave(null);
    Track.stop();
    $app.innerHTML = `
      <div class="signin">
        <img src="/icon-192.png" alt="">
        <h1>${esc(heading())}</h1>
        <a class="btn primary" id="plexBtn" href="#" target="_blank" rel="noopener" aria-disabled="true">Sign in with Plex</a>
        <div class="msg" id="signMsg" hidden></div>
      </div>`;
    document.getElementById("plexBtn").addEventListener("click", e => {
      // No code yet (the last request failed): a tap asks again.
      if (!url) { e.preventDefault(); if (!pinning) newPin(); return; }
      // A sized window on desktop, a tab on a phone. null: refused, so the
      // plain link opens it (and the tab stays for the user to close).
      const W = 600, H = 720, x = Math.max(0, (screen.availWidth - W) / 2), y = Math.max(0, (screen.availHeight - H) / 2);
      closeWin();
      let w = null;
      try { w = window.open(url, "plexSignIn", `width=${W},height=${H},left=${x},top=${y}`); } catch {}
      if (w) { e.preventDefault(); win = w; try { w.focus(); } catch {} }
      msg('Waiting for Plex<span class="dots"><i></i><i></i><i></i></span>');
      start();
    });
    document.addEventListener("visibilitychange", onVisible);
    if (error) msg(error, true);
    newPin();
  }

  function msg(html, err = false) {
    const m = document.getElementById("signMsg");
    if (!m) return;
    m.hidden = !html;
    m.className = "msg" + (err ? " err" : "");
    m.innerHTML = html;
  }

  // A failed code is asked for again by itself, waiting longer each time
  // (5 s, 15 s, then every 60 s), and on a tap: otherwise one failure
  // leaves Sign in dead until a reload, which the installed app hasn't got.
  let pinning = false, pinFails = 0, pinT = null, pinErr = false;
  async function newPin() {
    const b = document.getElementById("plexBtn");
    if (!b) return;
    url = null;
    pinning = true;
    clearTimeout(pinT);
    b.setAttribute("aria-disabled", "true");
    try {
      const r = await api("/api/auth/pin", {method: "POST"});
      if (!up) return;
      // forwardUrl: where Plex sends its window after approval.
      url = `${r.url}&forwardUrl=${encodeURIComponent(location.origin + "/signed-in.html")}`; made = Date.now();
      b.href = url;
      b.removeAttribute("aria-disabled");
      pinFails = 0;
      if (pinErr) { msg(""); pinErr = false; }
    } catch (e) {
      if (!up) return;
      msg(esc(e.message), true);
      pinErr = true;
      // Plain HTTP from outside the server's network (or a proxy that doesn't
      // say it's HTTPS): the server refuses until that changes, so no retry.
      if (e.body && e.body.code === "https_needed") return;
      pinT = setTimeout(() => { if (up && !url) newPin(); }, [5000, 15000][pinFails++] || 60000);
    } finally { pinning = false; }
  }

  function start() {
    if (polling) return;
    polling = true;
    clearTimeout(timer);
    timer = setTimeout(poll, 1000);
  }

  function onVisible() { if (document.visibilityState === "visible" && polling) { clearTimeout(timer); poll(); } }

  async function poll() {
    if (!up) return;
    let r;
    try { r = await api("/api/auth/pin"); }
    catch (e) { r = {state: "error", error: e.message}; }
    if (!up) return;
    if (r.state === "pending") { timer = setTimeout(poll, 1000); return; }
    polling = false;
    closeWin();
    if (r.state === "signed_in") { done(r.user); return; }
    msg(esc(r.error || "Sign-in failed. Try again."), true);
    newPin();   // a used, denied or expired PIN can't be reused
  }

  function done(user) {
    up = false;
    clearTimeout(timer);
    clearTimeout(pinT);
    closeWin();
    document.removeEventListener("visibilitychange", onVisible);
    // Someone else signed in on this page: start clean, so nothing the page
    // holds from the last person (History, search) shows.
    if (lastId != null && user && String(user.id) !== String(lastId)) { location.reload(); return; }
    Me.user = user;
    Track.resume();
    setLastHash("");
    route();
    DevPanel.restore();
  }

  // A PIN lasts 10 minutes: make a fresh one when coming back to an old screen.
  setInterval(() => { if (up && !polling && url && Date.now() - made > 9 * 60e3) newPin(); }, 30e3);

  return {show, get up() { return up; }};
})();

// The avatar in the History title bar: name, Admin (owner) and Sign out.
// The picture is one <img> kept for the whole visit and moved into each new
// title bar (a new <img> on each rebuild has to fetch and decode again, the
// server's avatar link likely redirecting first, so it flashes on every
// return to History). Until it has loaded the slot is the plain grey circle;
// if it fails, the initial shows there instead.
let face = null;   // {src, img, ok, failed}
function faceFor(src) {
  if (face && face.src === src) return face;
  const img = new Image();
  img.className = "avatar"; img.alt = ""; img.referrerPolicy = "no-referrer"; img.decoding = "async";
  const f = face = {src, img, ok: false};
  img.addEventListener("load", () => {
    (img.decode ? img.decode() : Promise.resolve()).catch(() => {}).then(() => {
      f.ok = true;
      const slot = document.querySelector("#acctBtn .avatar[data-face]");
      if (slot && face === f) slot.replaceWith(img);
    });
  }, {once: true});
  img.addEventListener("error", () => {
    f.failed = true;
    document.querySelector("#acctBtn .avatar[data-face]")?.removeAttribute("data-face");
  }, {once: true});
  img.src = src;
  return f;
}

function accountButton() {
  const u = Me.user;
  if (!u) return "";
  const f = u.thumb ? faceFor(u.thumb) : null;
  const face = `<span class="avatar"${f && !f.failed ? " data-face" : ""}>${esc((u.username || "?")[0].toUpperCase())}</span>`;
  return `<button class="iconbtn" id="acctBtn" type="button" aria-haspopup="menu" aria-expanded="false"
            aria-label="Account">${face}</button>`;
}

function wireAccountButton() {
  const b = document.getElementById("acctBtn");
  if (!b) return;
  // A loaded picture goes straight in, before the bar is ever painted.
  const slot = b.querySelector(".avatar[data-face]");
  if (slot && face && face.ok && face.src === Me.user?.thumb) slot.replaceWith(face.img);
  const bar = b.closest(".titlebar");
  const close = () => { bar.querySelector(".acct-menu")?.remove(); b.setAttribute("aria-expanded", "false");
                        document.removeEventListener("click", outside, true); };
  const outside = e => { if (!e.target.closest(".acct-menu, #acctBtn")) close(); };
  b.addEventListener("click", () => {
    if (bar.querySelector(".acct-menu")) { close(); return; }
    bar.insertAdjacentHTML("beforeend", `
      <div class="acct-menu" role="menu">
        <div class="who">${esc(Me.user.username)}</div>
        ${Me.user.usage ? `<div class="usage-note">Usage is recorded on this server.</div>` : ""}
        ${Me.admin ? `<a role="menuitem" href="/admin">Admin</a>` : ""}
        <button role="menuitem" type="button" id="signOut">Sign out</button>
      </div>`);
    b.setAttribute("aria-expanded", "true");
    document.addEventListener("click", outside, true);
    document.getElementById("signOut").addEventListener("click", async () => {
      Track.stop();
      try { await api("/api/auth/logout", {method: "POST"}); } catch {}
      // A fresh page: History, search and everything else the page kept in
      // memory go with the account (otherwise the next person to sign in sees
      // the last one's History). The reload shows sign-in.
      location.reload();
    });
  });
}

export {
  accountButton, Me, RES_H, resPref, SignIn, wireAccountButton
};
