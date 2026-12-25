// Media Clips: Full-quality stills (the Clip screen's tiles and the Done screen).

import "./clip/lines.js";   // load order
import {esc} from "./core.js";
import {shortTime} from "./util.js";

// A full-quality still as an object URL (also used by the Done screen).
async function loadStill(url) {
  let r;
  try { r = await fetch(url, {credentials: "same-origin"}); }
  catch { throw new Error("Can't reach Media Clips; reload the page."); }
  if (!r.ok) {
    let msg = `Server error ${r.status}`;
    try { msg = (await r.json()).error || msg; } catch {}
    throw new Error(msg);
  }
  return URL.createObjectURL(await r.blob());
}

// One <figure> from a Promise.allSettled result of loadStill.
const stillFig = (r, label, t, extra = "") => r.status === "fulfilled"
  ? `<figure><img src="${r.value}" alt="Frame at ${label}"><figcaption>${label} ${shortTime(t)}${extra}</figcaption></figure>`
  : `<figure><div class="msg err">${label} ${shortTime(t)}: ${esc(r.reason.message)}</div></figure>`;

// ---------- Done screen ----------
// Progress while queued or encoding, then the clip: player (stills if
// the browser can't play it), Share and Download, Keep in vault for
// share-only clips, Adjust clip (or Clip another part once kept), Done. The job lives on the
// server, so leaving and coming back (or reloading) picks it up again.

// ---------- Quick clip (#/quick/<session>) ----------
// For the in-the-moment case: the last dialogue lines before the playhead
// as big rows. Same picture as Dialogue mode: the first tap puts the box
// (Start and End tabs) round that line, the second stretches it to the line
// tapped, and the tabs drag line by line to adjust. Watch, or open the same
// range in the full editor. A tap doesn't pause the TV; its remote does.

export {
  loadStill, stillFig
};
