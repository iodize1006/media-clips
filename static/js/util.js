// Media Clips: API calls, time and language formatting, settings kept in this browser.

import {SignIn} from "./account.js";   // load order
import {ApiError} from "./core.js";
import {Track} from "./usage.js";

async function api(path, opts = {}) {
  let r;
  const method = (opts.method || "GET").toUpperCase(), t0 = performance.now();
  try {
    r = await fetch(path, {
      credentials: "same-origin", ...opts,
      headers: {"Accept": "application/json", "X-Media-Clips": "1",
                ...(opts.body ? {"Content-Type": "application/json"} : {}),
                ...(opts.headers || {})},
    });
  } catch (e) {
    if (e && e.name === "AbortError") throw e;    // called off by the page (a newer search): not a failure
    // Usually an expired Authelia session: the redirect to the login page is
    // cross-origin, so the browser blocks it and fetch just fails.
    Track.call(path, method, performance.now() - t0, 0, null, `${method} ${path.split("?")[0]}: ${e.message || e}`);
    // Offline says so; otherwise the login is the likely cause.
    throw new ApiError(navigator.onLine === false ? "No connection."
                       : "Can't reach Media Clips. Reload the page; the login may have expired.", 0);
  }
  if (!(r.headers.get("content-type") || "").includes("application/json")) {
    Track.call(path, method, performance.now() - t0, r.ok ? 299 : r.status, null, "not JSON");
    if (r.ok) Track.error(`Unexpected reply (not JSON) from ${method} ${path.split("?")[0]}`, {kind: "network", path});
    // 502–504 come from a proxy in front: the app is down or restarting.
    throw new ApiError(r.ok ? "Unexpected reply. The login may have expired; reload the page."
                       : r.status >= 502 && r.status <= 504 ? `Media Clips isn't answering (${r.status}). Try again in a moment.`
                       : `Server error ${r.status}`, r.status);
  }
  const body = await r.json();
  Track.call(path, method, performance.now() - t0, r.status, body,
             r.ok ? null : (body.error || body.confirm));
  // Signed out (session expired, or signed out elsewhere): the sign-in screen.
  // The code comes with a 409 when this browser's sign-in was a real one.
  if ((r.status === 401 || body.code === "signed_out") && !path.startsWith("/api/auth/")) SignIn.show();
  if (!r.ok) {
    let msg = body.error || body.confirm;
    if (!msg && Array.isArray(body.detail)) msg = body.detail.map(d => d.msg).join("; ");  // FastAPI 422
    throw new ApiError(msg || `Server error ${r.status}`, r.status, body);
  }
  return body;
}

// 14:10 under an hour, 1:02:03 at or over (same as clipper.short_time).
function shortTime(secs) {
  secs = Math.max(0, Math.floor(secs));
  const h = Math.floor(secs / 3600), m = Math.floor(secs % 3600 / 60), s = secs % 60;
  const p = n => String(n).padStart(2, "0");
  return h ? `${h}:${p(m)}:${p(s)}` : `${m}:${p(s)}`;
}

// To a tenth, for copying: 14:10.3, 1:02:03.0.
function exactTime(secs) {
  const t = Math.max(0, Math.round(secs * 10));
  return `${shortTime(t / 10 + .001)}.${t % 10}`;
}

// "Today, 11:42 PM" / "Yesterday, ..." / "Oct 9, 11:42 PM" (year added if not this year).
function fmtWhen(iso) {
  const d = new Date(iso), now = new Date();
  const day = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86400000);   // round: DST days aren't 24 h
  const time = d.toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
  if (diff === 0) return `Today, ${time}`;
  if (diff === 1) return `Yesterday, ${time}`;
  const opts = {month: "short", day: "numeric"};
  if (d.getFullYear() !== now.getFullYear()) opts.year = "numeric";
  return `${d.toLocaleDateString([], opts)}, ${time}`;
}

// "23 h" / "40 min" until an epoch time in seconds (a temporary clip's expiry).
function fmtLeft(epoch) {
  const s = epoch - Date.now() / 1000;
  if (s >= 3600) return `${Math.floor(s / 3600)} h`;
  if (s >= 60) return `${Math.floor(s / 60)} min`;
  return "under a minute";
}

// Plex/ffprobe give ISO 639-2 codes (eng, jpn, fre...). Names for the common ones.
const LANGS = {eng: "English", jpn: "Japanese", fre: "French", fra: "French", ger: "German",
  deu: "German", spa: "Spanish", ita: "Italian", kor: "Korean", chi: "Chinese", zho: "Chinese",
  por: "Portuguese", rus: "Russian", dan: "Danish", swe: "Swedish", nor: "Norwegian", nob: "Norwegian", fin: "Finnish",
  dut: "Dutch", nld: "Dutch", pol: "Polish", cze: "Czech", ces: "Czech", hun: "Hungarian", gre: "Greek", ell: "Greek",
  tur: "Turkish", ara: "Arabic", heb: "Hebrew", hin: "Hindi", tha: "Thai", vie: "Vietnamese", ind: "Indonesian",
  may: "Malay", msa: "Malay", ukr: "Ukrainian", rum: "Romanian", ron: "Romanian", ice: "Icelandic", isl: "Icelandic",
  cat: "Catalan", baq: "Basque", eus: "Basque", glg: "Galician", hrv: "Croatian", srp: "Serbian", slv: "Slovenian",
  slo: "Slovak", slk: "Slovak", bul: "Bulgarian", est: "Estonian", lav: "Latvian", lit: "Lithuanian", fil: "Filipino",
  tgl: "Tagalog", und: "Unknown"};
const langName = code => LANGS[code] || code || "?";

// "row/ROW/RATING_KEY" or "now/SESSION_KEY": the tail of a Clip or Done route.
const itemPath = item => (item.library_key ? `lib/${item.library_key}` : item.session_key
  ? `now/${encodeURIComponent(item.session_key)}` : `row/${item.row_id}/${item.rating_key}`) + (item.fromSearch ? "?from=search" : item.fromHistory ? "?from=history" : "");
// A History row's name in `known`: its play, or without Tautulli (one row a title) its item.
const rowId = r => String(r.row_id ?? `lib:${r.rating_key}`);
// The item as API parameters: a library pick, a live session or a history row.
const itemParams = item => item.library_key ? {library_key: Number(item.library_key)}
  : item.session_key ? {session_key: item.session_key}
  : {row_id: Number(item.row_id), rating_key: Number(item.rating_key)};

// The app's name at the top of the page: a development copy's says so (APP_VARIANT, web/variant.py).
const heading = () => (document.querySelector('meta[name="mc-heading"]') || {}).content || "Media Clips";

// Settings live in this browser (phone and desktop each keep their own).
// burnIn: "match" (as the viewing had it) | "on" | "off".
const Settings = (() => {
  const KEY = "mediaclips.settings", DEFAULTS = {burnIn: "match", recentOpen: true, spoilers: "on",
                                           countsAsWatched: "stop", dlgLang: "eng", dlgCommentary: "off", attrib: "off",
                                           findView: "frames",   // Find's last view, lines or frames
                                           magnet: "on",         // Refine's snapping magnet
                                           resDefault: "720"};   // new clips' resolution, capped to the source and account
  let cur = {...DEFAULTS};
  try { Object.assign(cur, JSON.parse(localStorage.getItem(KEY) || "{}")); } catch {}
  return {
    get: k => cur[k],
    set(k, v) { cur[k] = v; try { localStorage.setItem(KEY, JSON.stringify(cur)); } catch {} },
  };
})();

export {
  api, exactTime, fmtLeft, fmtWhen, heading, itemParams, itemPath, langName, rowId, Settings, shortTime
};
