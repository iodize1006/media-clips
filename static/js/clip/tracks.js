// Media Clips: Clip screen: audio and subtitle tracks.

import {drafts, el, st} from "./clip.js";   // load order
import {esc} from "../core.js";
import {OUT_OF_SYNC, TrackPick} from "../trackpick.js";
import {Me} from "../account.js";
import {langName} from "../util.js";
import {renderAdvSum} from "./preview.js";
import {GIF_MAX, isGif, loadLines} from "./export.js";
import {remember, syncPreview} from "./range.js";
import {updateTiles} from "./refine.js";
import {dlgTrack, emptyTrack, langNorm, langOk, textLang, textTracks, trackInfo} from "./find.js";
import {dHoldSpot, dNotes, dTrackChanged, matchesAudio, pickerOrder, plainFirst, voicesMap} from "./lines.js";

// ----- audio track (the server's match by default; the picker overrides) -----

const CHANNELS = {1: "mono", 2: "2.0", 6: "5.1", 8: "7.1"};
const audioTrack = () => (st.d.audio.tracks || [])[st.audio] || null;
// Audio tags: the three-letter language code, then what's heard: "JPN
// Voices"; two or more voices tracks in a language numbered in file order
// ("ENG Voices 1", "ENG Voices 2": dubs, or stereo + 5.1); "ENG Commentary"
// and "ENG Described" (audio description) never count as voices, numbered
// only when there are two. No code when the language is unknown. Kinds from
// the server (app.audio_roles). index -> tag.
const LANG2 = {en: "eng", ja: "jpn", es: "spa", fr: "fre", de: "ger", it: "ita", pt: "por", zh: "chi", ko: "kor",
               ru: "rus", ar: "ara", hi: "hin", nl: "dut", sv: "swe", no: "nor", da: "dan", fi: "fin", pl: "pol",
               tr: "tur", el: "gre", he: "heb", th: "tha", vi: "vie", id: "ind", ms: "may", cs: "cze", hu: "hun",
               ro: "rum", uk: "ukr", ca: "cat", hr: "hrv", sr: "srp", bg: "bul", sk: "slo", sl: "slv", et: "est",
               lv: "lav", lt: "lit", is: "ice", fa: "per", bn: "ben", ta: "tam", te: "tel", ur: "urd", tl: "tgl",
               eu: "baq", gl: "glg", cy: "wel", ga: "gle", la: "lat"};
const langCode = l => { const n = langNorm(l); return (LANG2[n] || (n && n !== "und" ? n : "")).toUpperCase(); };
const lang3 = l => { const n = langNorm(l); return LANG2[n] || (n && n !== "und" ? n : ""); };
const AUDIO_WORD = {voices: "Voices", commentary: "Commentary", described: "Described"};
function audioTags() {
  const tracks = st.d.audio.tracks || [], per = {}, seen = {}, out = new Map();
  const key = t => `${langCode(t.lang)}|${t.kind || "voices"}`;
  for (const t of tracks) per[key(t)] = (per[key(t)] || 0) + 1;
  for (const t of tracks) {
    const k = key(t), word = AUDIO_WORD[t.kind] || "Voices";
    seen[k] = (seen[k] || 0) + 1;
    out.set(t.index, `${langCode(t.lang)} ${word}${per[k] > 1 ? ` ${seen[k]}` : ""}`.trim());
  }
  return out;
}
// "English · EAC3 5.1 · Commentary"
// The file's facts ("English · AAC 2.0"); its own title ("Harbor Studio Dub") goes after, in grey in the picker.
// Codec names are the owner's: others see "English · 5.1".
const audioMain = t => `${langName(t.lang)} · ${Me.admin ? `${(t.codec || "?").toUpperCase()} ` : ""}${CHANNELS[t.channels] || `${t.channels}ch`}`;
const audioLabel = t => `${audioMain(t)}${t.title ? ` · ${t.title}` : ""}`;

// Header: "Japanese audio · SDR", following the picker; detail on hover.
function renderSrc() {
  const d = st.d, t = audioTrack();
  el.srcLine.textContent = `${langName(t ? t.lang : (d.audio.desc || "").split(" ")[0])} audio · ${d.hdr ? "HDR → SDR" : "SDR"}`;
  el.srcLine.title = `${t ? audioLabel(t) : d.audio.desc} · ${d.tonemap}`;
}

// Media Clips' word for each: "JPN Voices", "ENG Voices 1" (audioTags);
// "No matching dialogue" in the grey line under voices that listening
// found no English text for (analysis.audio_text, so it fills in once the
// tracks are read).
function fillAudioPicker() {
  if (!el.audioSel) return;
  const tracks = st.d.audio.tracks || [], tags = audioTags();
  const none = ((st.d.subtitles.analysis || {}).audio_text) || {};
  // Only voices with no text that fits them (a dub script the rules paired,
  // or commentary by its flags, isn't "no dialogue").
  const vm = voicesMap(), noText = t => (!t.kind || t.kind === "voices") && none[String(t.index)] === "none"
    && !textTracks().some(x => { const a = trackInfo(x); return a && a.role === "full" && !emptyTrack(x) && langOk(x) && matchesAudio(x, vm, t); });
  const html = tracks.map(t => TrackPick.option(t.index, false, audioMain(t), tags.get(t.index) || "",
    [t.title, noText(t) && "No matching dialogue"])).join("");
  if (el.audioSel.innerHTML !== html) el.audioSel.innerHTML = html;
  el.audioSel.value = String(st.audio);
  dVoicesPill();
}
function dVoicesPill() {
  const b = el.dvoices;
  if (!b) return;
  const tracks = st.d.audio.tracks || [], aud = audioTrack();
  b.hidden = tracks.length < 2 || !aud;
  if (b.hidden) return;
  let tag = audioTags().get(aud.index) || `${langName(aud.lang)} audio`;
  // Voices in another language than the lines: "POL Voices → ENG text", the
  // track labels' wording (on a film with 17 dubs the lines are English for
  // every one, and nothing else says why).
  const dt = (!aud.kind || aud.kind === "voices") && dlgTrack(), tl = dt && lang3(textLang(dt));
  if (tl && lang3(aud.lang) && tl !== lang3(aud.lang)) tag += ` → ${langCode(textLang(dt))} text`;
  if (b.textContent !== tag) b.textContent = tag;
  b.setAttribute("aria-label", `Audio track: ${tag}`);
  if (!b._wired) { b._wired = true; b.addEventListener("click", () => TrackPick.open(el.audioSel)); }
}
function buildAudioPicker() {
  const tracks = st.d.audio.tracks || [];
  el.audioRow.hidden = tracks.length < 2;            // nothing to choose between
  fillAudioPicker();
  el.audioSel.addEventListener("change", () => {
    dHoldSpot();              // the selection stays where it is on screen
    st.audio = Number(el.audioSel.value);
    // The lines follow the voices: a pick from Lines from another track was
    // for the voices before. Burned-in subtitles follow too, to the text for
    // these voices, when one fits.
    st.dlgPick = null;
    fitBurn();
    drafts.add(st.key);
    remember();
    renderSrc();
    dTrackChanged();          // a dub's own script goes with its audio
  });
}

// Burned-in subtitles to the text for the voices heard, when one fits and
// the track now isn't one of them. On an audio change, and while the
// start track is a guess (st.burnAuto: no viewing named one) when the
// screen opens on other voices than the server's (a search hit's version)
// or the file's reading arrives after the open. The server makes the same
// pick for the open itself (web/api_play._start_sub).
// No text written for the voices heard (an English dub with only the
// translation, whose words aren't the ones spoken): their signs/songs track
// (titled so first, then forced, then file order), else Off. Only once the
// file is read and the voices' language is known; null otherwise (the start
// track stands). Off set this way is st.burnOffAuto, so voices
// with text turn burn-in back on.
// Known to have no text for these voices, not just unknown (the server's
// _nothing_for): listening found none for this audio track, or every full
// dialogue track's voices are known (paired, or a voices language).
function nothingFor(aud) {
  const an = st.d.subtitles.analysis || {};
  if (String((an.audio_text || {})[String(aud.index)]) === "none") return true;
  const vm = voicesMap();
  return textTracks().filter(t => { const a = trackInfo(t); return a && a.role === "full" && langOk(t); })
    .every(t => { const v = vm.get(String(t.id)); return !!v && !v.loose && (v.audio != null || !!v.lang); });
}
function noFitBurn() {
  const aud = audioTrack(), lang = aud && lang3(aud.lang);
  if (!st.d.subtitles.analysis || !lang || (aud.kind && aud.kind !== "voices")) return null;
  if (!nothingFor(aud)) return null;
  const rank = t => (/sign|song/i.test(t.title || "") ? 0 : 2) + (t.forced ? 0 : 1);
  const signs = burnTracks().map((t, i) => [t, i]).filter(([t]) => { const a = trackInfo(t);
    return a && a.role === "partial" && !a.out_of_sync && lang3(textLang(t)) === lang; })
    .sort((x, y) => rank(x[0]) - rank(y[0]) || x[1] - y[1]).map(x => x[0]);
  return signs[0] || "off";
}
function fitBurn() {
  if (!subsOn() && !st.burnOffAuto) return false;
  const vm = voicesMap(), cur = curTrack();
  const fit = plainFirst(burnTracks().filter(t => { const a = trackInfo(t);
    return a && a.role === "full" && !emptyTrack(t) && langOk(t) && matchesAudio(t, vm); }));
  let to = fit.length ? (cur && fit.includes(cur) ? cur : fit[0]) : noFitBurn();
  if (to == null) return false;
  if (to === "off") {
    if (!subsOn()) return false;
    st.subs = false; st.burnOffAuto = true;
  } else {
    if (subsOn() && to === cur) return false;
    st.subId = String(to.id);
    if (st.burnOffAuto) { st.subs = true; st.burnOffAuto = false; }
  }
  renderSubs();
  return true;
}
function autoFitBurn() {
  if (!st.burnAuto || !fitBurn()) return;
  dTrackChanged();
  dNotes();
}

// ----- subtitles: track, burn-in switch and the dialogue check -----

const IMAGE_SUBS = new Set(["pgs", "hdmv_pgs_subtitle", "vobsub", "dvd_subtitle", "dvdsub"]);
const CC_IN_VIDEO = new Set(["eia_608", "eia_708", "cea_608", "cea_708", "cc_dec"]);   // captions inside the video stream
const SUB_NAMES = {subrip: "SRT", srt: "SRT", ass: "ASS", ssa: "SSA", webvtt: "VTT", vtt: "VTT",
                   mov_text: "MOV_TEXT", pgs: "PGS", hdmv_pgs_subtitle: "PGS", vobsub: "VobSub",
                   dvd_subtitle: "VobSub", dvdsub: "VobSub"};

// "English · ASS", "English · SRT (external file)", "English · PGS (image)"
// for the owner; others see the language (codec names mean nothing to most
// people), the tags and notes (SDH, forced) still beside it.
function trackLabel(tr) {
  const fmt = Me.admin ? ` · ${SUB_NAMES[tr.codec] || (tr.codec || "?").toUpperCase()}` : "";
  const extra = !Me.admin ? "" : tr.external ? " (external file)" : (IMAGE_SUBS.has(tr.codec) ? " (image)" : "");
  // Once the file has been read, the language of the text itself; the tag
  // too when they differ (dual-audio anime tags subtitles by their audio).
  const tl = textLang(tr), tagged = langNorm(tr.lang) && langNorm(tr.lang) !== "und" && langNorm(tl) !== langNorm(tr.lang)
    ? ` (tagged ${langName(tr.lang)})` : "";
  return `${langName(tl)}${fmt}${extra}${tagged}`;
}

// The one track this screen uses for the dialogue list, burn-in and the
// stills (Save sends its id). Starts on the backend's default; the
// Subtitle track picker changes it. Never written back to Plex.
// Tracks that can be burned in: not captions carried inside the video
// (EIA-608 on WEB-DLs; no stream for ffmpeg's subtitles filter, and a row
// reading "? · EIA_608" would look as if it could).
const burnTracks = () => (st.d.subtitles.tracks || []).filter(t => !CC_IN_VIDEO.has(t.codec));
function curTrack() {
  return burnTracks().find(t => String(t.id) === String(st.subId)) || null;
}
function subsOn() { return !!curTrack() && (st.subs == null ? st.d.subtitles.default_on : st.subs); }
const imageTrack = () => { const t = curTrack(); return !!t && IMAGE_SUBS.has(t.codec); };
// Stills get subtitles drawn in only for an image track that will be burned in.
const drawSubsOnStills = () => subsOn() && imageTrack() && !isGif();

// The burn-in tracks named as Lines from another track names them
// ("English · SRT · ENG Voices 2 → ENG text"; with only "English · SRT"
// three times over, picking the burn-in track is guess and check), in the
// same order. Filled again when the tracks have been read.
// A subtitle track's option for a picker: the file's facts, Media
// Clips' word as a tag, the file's own title (and forced) as a note.
// SDH (hearing-impaired: the title says so, or the rules read [sound cues]
// in it). A grey tag beside the word, not in the grey line, where it's easy
// to miss (a full track and its SDH copy both read "Matches audio", with
// nothing else in the tags to say why there are two).
function sdhTrack(t) { const a = t && trackInfo(t); return !!t && (!!(a && a.hi) || /\b(?:sdh|cc)\b/i.test(t.title || "")); }
const subTags = (t, what) => [what, sdhTrack(t) && "SDH"].filter(Boolean);
const tagPills = (t, what) => subTags(t, what).map(x => ` <span class="tp-tag">${esc(x)}</span>`).join("");
// The grey line: the script's name, "✓ Validated" when what the track is
// was checked rather than guessed (listening, Whisper Identify, or a label
// set by hand; no mark means the rules' guess), forced, the file's title.
// The owner also sees how (" · by listening", " · by hand"), to know what
// to fix when a pill looks wrong; others see the mark alone.
const validated = t => {
  const a = trackInfo(t), all = (st.d.subtitles.analysis || {}).tracks || {};
  if (!a) return "";
  const b = (a.same_as && all[String(a.same_as)]) || a;     // an SDH copy: its indexed track's
  const how = a.label || b.labelled ? "by hand" : a.role === "full" && b.matched ? "by listening" : "";
  return how ? (Me.admin ? `✓ Validated · ${how}` : "✓ Validated") : "";
};
const syncMark = (t, vm) => (trackInfo(t) || {}).out_of_sync ? OUT_OF_SYNC : vm && matchesAudio(t, vm) ? "Matches audio" : "";
const subNotes = (t, name) => [name, validated(t), t.forced && "forced", t.title];
const subOption = (t, what, selected, name, vm) => TrackPick.option(t.id, selected, trackLabel(t), subTags(t, what), subNotes(t, name),
                                                                    syncMark(t, vm));
// Subtitles: Off, then the tracks, with no separate Burn in switch (which
// track is picked only matters when burning one in). Picking a track burns
// it in; Off burns none. The audio decides the lines: a track picked here is
// used for them only when it is one of the texts that fit the voices heard,
// or when none does, and never while it isn't burned in (find.js dlgTrack).
function fillTrackPicker() {
  if (!el.trackSel) return;
  const rows = pickerOrder(burnTracks());
  const vm = voicesMap(), html = TrackPick.option("off", false, "Off", "", [])
    + rows.map(([t, what, name]) => subOption(t, what, false, name, vm)).join("");
  if (el.trackSel.innerHTML !== html) el.trackSel.innerHTML = html;
  el.trackSel.value = subsOn() ? String(st.subId) : "off";
}
function buildTrackPicker() {
  el.trackRow.hidden = isGif() || !burnTracks().length;
  fillTrackPicker();
  el.trackSel.addEventListener("change", () => {
    const v = el.trackSel.value;
    st.burnAuto = false;                  // picked by hand: never moved for the open again
    st.burnOffAuto = false;                // Off by hand stays Off
    if (v === "off") st.subs = false;
    else {
      st.subId = v;
      st.subs = true;                     // the audio still decides the lines (find.js dlgTrack)
    }
    drafts.add(st.key);
    remember();
    setupDialogue();
    renderSubs();
    dTrackChanged();
    dNotes();                             // the ⓘ's burn-in line follows
  });
}

// The dialogue track is read as soon as the Clip screen shows it.
function setupDialogue() {
  const dt = dlgTrack();
  if (dt) loadLines(dt.id);
}

function renderSubs() {
  fillTrackPicker();
  updateTiles();
  syncPreview();
  renderAdvSum();
}

// The line above Export: what the export will be, at a glance. Tapping it
// (or its sliders icon) opens the clip options card.
// Size and time estimate: size is the smaller of the source's share of the
// range and a per-resolution ceiling, plus audio; time is a word from a
// speed: this server's own (the median of its last exports on this encoder
// and kind, speeds.py), else the table measured on one server with Quick
// Sync (SDR ~10x realtime, HDR ~3x, image subtitles ~1.5x, 4K HDR ~1x).
const SPEED_TABLE = {hdr4k: 1, image: 1.5, hdr: 3, sdr: 10};
const CEIL_MBPS = {480: 1.5, 720: 3.5, 1080: 7, 2160: 20};
function estimate(len) {
  const d = st.d, dur = d.duration || 1;
  // A GIF: as gif.budget_px: the pixels that keep it under
  // 3 MB at 0.4 bytes a pixel a frame, between a 360 and a 480 px wide 16:9
  // picture, at 12 fps: a 2 s GIF about 1.2 MB, a 10 s one about 3.5 MB.
  // Grainy films come out bigger, clean or still scenes smaller.
  if (isGif()) {
    const secs = Math.min(len, GIF_MAX), px = Math.min(129600, Math.max(72900, 3e6 / (.4 * 12 * Math.max(secs, .1))));
    const kb = Math.max(100, Math.round(.4 * px * 12 * secs / 1e3 / 100) * 100);
    return {bytes: kb * 1e3, size: kb >= 1000 ? `about ${(kb / 1000).toFixed(1)} MB` : `about ${kb} KB`, word: "under a minute to export"};
  }
  const share = d.file_bytes ? d.file_bytes * len / dur : Infinity;
  const ceil = (CEIL_MBPS[st.res] || 7) * 1e6 / 8 * len;
  const bytes = Math.min(share, ceil) + 192e3 / 8 * len;
  const image = subsOn() && curTrack() && IMAGE_SUBS.has(curTrack().codec);
  const kind = d.hdr && st.res >= 2160 ? "hdr4k" : image ? "image" : d.hdr ? "hdr" : "sdr";
  const speed = (d.export_speeds || {})[kind] || SPEED_TABLE[kind];
  const secs = len / speed;
  // How long the export takes, said as that ("About a minute" alone doesn't say what it measures).
  const word = secs < 45 ? "under a minute to export" : secs < 120 ? "about a minute to export" : secs < 600 ? "a few minutes to export" : "10+ minutes to export";
  const size = bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1e6 / (bytes > 1e8 ? 10 : 1)) * (bytes > 1e8 ? 10 : 1))} MB`;
  return {bytes, size: `about ${size}`, word};
}

export {
  audioMain, audioTags, audioTrack, autoFitBurn, buildAudioPicker, buildTrackPicker, burnTracks, CC_IN_VIDEO,
  curTrack, drawSubsOnStills, dVoicesPill, estimate, fillAudioPicker, fillTrackPicker, IMAGE_SUBS,
  imageTrack, lang3, langCode, renderSrc, renderSubs, sdhTrack, setupDialogue, SUB_NAMES, subNotes,
  subsOn, subTags, syncMark, tagPills, trackLabel
};
