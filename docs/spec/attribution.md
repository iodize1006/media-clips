# Media Clips — Spec: Attribution

Current behaviour only. A clip sent over text loses its filename and `title` tag, so the picture says where it's from.

## What it draws

- One fixed label, not configurable (`attribution.fixed`). Parts joined with ` · `: an episode gets title, episode code, timestamp (no episode title); a movie gets title, year, timestamp. `Copper Kites · S1 E5 · 14:10`; `Quiet Orchard (2001) · 1:12:05`.
- **Episode code:** `S2 E6`, no padding (padding is for sorting filenames, which keep `S02E006`), with a space so the numbers read apart.
- **Up to two lines:** everything on one line when it fits whole; otherwise the title (and year) on line 1 and the rest on line 2: `Keepers of the Distant Harbour` / `S1 E3 · 10:47`.
- The timestamp is the clip's Start, whole seconds.
- A title already ending in a year (`Harbor Lights (2005)`) doesn't get it twice.
- No watermark, tag or clip date.

## Look

- DejaVu Sans Bold, white, faint soft shadow, in a rounded black box at 40% opacity.
- Font 3.2% of the output height (about 23 px at 720p, 35 px at 1080p), never under 14 px; margin 3% of the output height from top and side; 0.18 × font size between the lines.
- Each line at most 70% of the output width, shortened on its own: the title with "…" (never below 6 characters); the episode code and timestamp never are.
- **Top left**, always. No bottom corners: phone players cover them, and subtitles sit there.
- **Shown 4 s, then a 0.5 s fade-out**: orientation at the start without watermarking the whole clip. A clip under 6 s keeps it throughout.
- **GIFs** have no attribution (a GIF has its caption instead).

## Settings

- **Gear** (per browser): **Attribution on for new clips** in Editor (Off). The only setting.
- **Per clip** (Clip options card): an Attribution switch whose description is the line itself, live as Start moves. Part of the draft; the summary line adds "Attribution". Not in GIF.

## How

- `attribution.py` draws the label as a PNG with Pillow (`drawtext` can't round corners or measure for trimming).
- `build_cmd` adds it as a second, looped input (`-loop 1 -framerate <fps> -t <length>`, right after the source's `-i`) and overlays it after the scale and before `format=nv12`, at `x=m`, `y=m`. The fade is `fade=t=out:alpha=1` on the label branch; with image subtitles the label is shifted by the pre-roll.
- **The pane:** the label is drawn over the preview frame (`tileAttrib` in `static/js/clip/export.js`, sized and placed as the encode does), on the Start tile always and on the End tile only for a clip under 6 s.
- **Save frame** draws it into the saved still when the clip has attribution on (`/api/still` `at_start`, `at_parts`: any parts turn it on; the label drawn is the fixed one), sized to the still.
- **Keep in vault:** a copy keeps it; a re-encode draws it again from the record.
- **Share title:** the attribution line (`attrib_text` in the job view).
- **API:** `POST /api/clips` `attrib`: null = off, anything else = on. The server draws the fixed label whatever corner, parts and fade say; the page sends the fixed values (`{corner: "tl", parts, fade: 4}`). Job views and records carry `attrib` and `attrib_text`.

## Other scripts

DejaVu has no Chinese, Japanese, Korean or Thai letters. Those are drawn in Noto Sans CJK Bold and Loma Bold, run by run, on the same baseline (`attribution._Fonts`); a label without any is drawn exactly as with DejaVu alone. Chinese characters take their Japanese shapes, since a title doesn't say which language it's in.
