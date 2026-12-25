// Media Clips: Usage and error reports for /admin (screens, taps by button name, page errors).

import "./trackpick.js";   // load order
import {ApiError} from "./core.js";
import {Me} from "./account.js";

// Screens (time on each), taps by button name (never typed text), searches
// (counts, not the query), actions, and trouble signs: an error shown, a
// refused request, three quick taps on one thing. Script errors and an
// unreachable server go in as error reports. Batched to /api/telemetry,
// only while the server has them on (Me.user.usage / .errors); kept on the
// server, nowhere else.
const Track = (() => {
  const session = (self.crypto?.randomUUID?.() || Math.random().toString(36).slice(2) + Date.now().toString(36)).slice(0, 36);
  let screen = null, prev = null, since = performance.now(), cont = false, timer = null, lastNet = 0;
  const q = [], errs = [], taps = [], shown = new Map();
  let stopped = false;
  const usage = () => !stopped && Me.user?.usage === true;
  const errorsOn = () => !stopped && Me.user ? Me.user.errors !== false : false;

  // The sign-in ended: nothing more is recorded or sent until the next one.
  // What was waiting is dropped, as it could only be refused, or land on
  // whoever signs in next.
  function stop() {
    stopped = true;
    clearTimeout(timer); timer = null;
    q.length = errs.length = 0;
  }
  function resume() { stopped = false; }

  function push(kind, target, value, props) {
    if (!usage()) return;
    const e = {t: Date.now(), screen, kind};
    if (target != null) e.target = String(target).slice(0, 80);
    if (value != null && isFinite(value)) e.value = value;
    if (props) e.props = props;
    q.push(e);
    if (q.length > 300) q.splice(0, q.length - 300);
    if (q.length >= 30) flush(); else if (!timer) timer = setTimeout(flush, 15000);
  }
  function error(message, extra = {}) {
    if (!errorsOn() || errs.length >= 10) return;
    errs.push({t: Date.now(), screen, message: String(message || "").slice(0, 500), ...extra});
    clearTimeout(timer); timer = setTimeout(flush, 1000);
  }
  function flush() {
    clearTimeout(timer); timer = null;
    if (!Me.user || (!q.length && !errs.length)) return;
    const body = JSON.stringify({session, now: Date.now(), events: q.splice(0, 100), errors: errs.splice(0, 20)});
    fetch("/api/telemetry", {method: "POST", credentials: "same-origin", keepalive: body.length < 60000,
      headers: {"Content-Type": "application/json", "X-Media-Clips": "1"}, body}).catch(() => {});
    if (q.length) timer = setTimeout(flush, 2000);
  }

  // The time on a screen, sent as it's left: prev/next say where from and
  // to, so the server can tell a back-out (next = prev) from moving on.
  function leave(next) {
    if (screen) push("screen", null, Math.round((performance.now() - since) / 100) / 10,
                     {prev, next, ...(cont ? {cont: true} : {})});
  }
  function enter(name) {
    if (name === screen) return;
    leave(name);
    prev = screen; screen = name; since = performance.now(); cont = false;
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { leave("away"); flush(); }
    else { since = performance.now(); cont = true; }
  });
  window.addEventListener("pagehide", flush);

  // A tap's name: data-track, then id, aria-label or short text, else
  // the element's kind. Numbers (times, counts) are dropped from text.
  // Inside lists, rows and sheets (titles, episode names, dialogue lines)
  // only data-track, id or the kind: never the text or aria-label, which
  // carry what someone opened or searched for.
  const CONTENT = "li, .row, .sr-item, .sr-line, .sr-sheet, [role=dialog], [data-trk], [data-menu], " +
                  "[data-tmenu], [data-unscope], [data-unmark], [data-remove]";
  function kind(el) {
    const key = Object.keys(el.dataset)[0];
    if (key) return `[data-${key.replace(/[A-Z]/g, c => "-" + c.toLowerCase())}]`;
    return el.tagName.toLowerCase() + (el.classList[0] ? "." + el.classList[0] : "");
  }
  function label(el) {
    if (el.dataset.track) return el.dataset.track;
    if (el.id) return "#" + el.id;
    if (el.closest(CONTENT)) return kind(el);
    const aria = el.getAttribute("aria-label");
    if (aria) return aria.slice(0, 60);
    const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
    if (txt && txt.length <= 32) return txt.replace(/\d+([:.]\d+)*/g, "#");
    return kind(el);
  }
  const TAPPABLE = "button, a[href], [role=button], [role=menuitem], [role=tab], [role=option], select, summary, " +
                   "label, input[type=checkbox], input[type=radio], input[type=range], [data-track]";
  document.addEventListener("click", e => {
    const el = e.target.closest && e.target.closest(TAPPABLE);
    const name = el ? label(el) : null;
    if (name) push("tap", name);
    // Rage: three taps on the same thing (or the same dead spot) within a second.
    const key = name || (e.target.closest?.("[class]")?.classList[0] || e.target.tagName || "").toString();
    const now = performance.now();
    taps.push({key, at: now});
    while (taps.length && now - taps[0].at > 1000) taps.shift();
    if (taps.filter(t => t.key === key).length === 3) push("rage", name || `dead: ${key}`);
  }, true);

  // An error the page shows (.err, role=alert), once per text per 10 s.
  function seen(node) {
    const el = node.nodeType === 1 ? node : node.parentElement;
    const box = el && el.closest && el.closest(".err, [role=alert]");
    if (!box || box.closest("[hidden]")) return;
    const text = (box.textContent || "").replace(/\s+/g, " ").trim();
    if (!text) return;
    const now = Date.now();
    if (now - (shown.get(text) || 0) < 10000) return;
    shown.set(text, now);
    push("error_shown", text.slice(0, 80));
  }
  new MutationObserver(list => {
    if (!usage()) return;
    for (const m of list) {
      if (m.type === "characterData") seen(m.target);
      else m.addedNodes.forEach(n => {
        seen(n);
        if (n.nodeType === 1 && n.querySelectorAll) n.querySelectorAll(".err, [role=alert]").forEach(seen);
      });
    }
  }).observe(document.documentElement, {childList: true, subtree: true, characterData: true});

  window.addEventListener("error", e => {
    if (!e.message) return;
    error(e.message, {where: `${(e.filename || "").split("/").pop()}:${e.lineno}:${e.colno}`,
                      stack: e.error && e.error.stack ? String(e.error.stack).slice(0, 4000) : undefined});
  });
  window.addEventListener("unhandledrejection", e => {
    const r = e.reason;
    if (r instanceof ApiError) return;          // already counted as a refusal or a connection error
    error(r && r.message ? `${r.name || "Error"}: ${r.message}` : String(r),
          {stack: r && r.stack ? String(r.stack).slice(0, 4000) : undefined});
  });

  // From api(): every call's outcome. Paths lose their IDs.
  const pattern = path => path.split("?")[0].replace(/\/[0-9a-f]{8,}(?=\/|$)/g, "/#").replace(/\/\d+(?=\/|$)/g, "/#");
  function call(path, method, ms, status, body, msg) {
    const what = `${method} ${pattern(path)}`;
    if (status === 0) {
      // Unreachable: once a minute at most (a dropped connection retries a lot).
      if (Date.now() - lastNet > 60000) { lastNet = Date.now(); error(msg, {kind: "network", path: what}); }
      return;
    }
    if (status >= 400) { push("api_error", what, status, {msg: String(msg || "").slice(0, 80)}); return; }
    if (/^\/api\/(library\/)?search\b/.test(path)) {
      const p = new URLSearchParams(path.split("?")[1] || "");
      const n = body && body.titles !== undefined
        ? (body.titles?.rows?.length || 0) + (body.dialogue?.total?.lines || 0)
        : (Array.isArray(body?.rows) ? body.rows.length : Array.isArray(body?.results) ? body.results.length : null);
      push("search", path.startsWith("/api/library/") ? "library" : "search", n,
           {ms: Math.round(ms), q_len: (p.get("q") || "").length,
            titles: p.get("titles") !== "false", dialogue: p.get("dialogue") !== "false"});
    } else if (method !== "GET") {
      push("action", what, Math.round(ms));
    }
  }

  return {enter, push, error, call, flush, stop, resume};
})();

// ---------- account (multi-user) ----------

export {
  Track
};
