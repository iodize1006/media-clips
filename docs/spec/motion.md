# Media Clips — Spec: Motion

Current behaviour only. Code: `MotionTokens` and `DevPanel` in `static/js/devpanel.js`, `Motion` in `static/js/shared.js`.

## Rules

- Motion answers "what did my tap just do?", near the finger, short and slow. Character comes from things changing shape (Export becoming the button), not from distance travelled.
- Nothing flies from one screen to another; nothing travels more than about a third of the screen; no motion hides or blocks the next control.
- Cheap properties where possible (opacity, transform); no animation per row of a long list.
- Reduced motion (`prefers-reduced-motion`) turns animations off: the four duration tokens are 0 ms (in the styles and in `Motion.ms`), and follow the setting if it changes while the page is open. Two cues still show for their time without moving: the length-limit colour (`Motion.hold("flash")`) and the play / pause glyph (held 350 ms). The snap flash keeps its fading line; the search eye's ping ring is off.

## Tokens

- **Four durations** (`MotionTokens.DEF`), written to `:root` as `--m-<name>` for the styles and read by scripts with `Motion.ms(name)`:
  - `quick` 120 ms: press and colour feedback, chevrons, a let-go handle settling.
  - `base` 200 ms: fades, small moves, screen changes, sheets' contents, pills stacking, Refine's reframe and relayout glides, notes.
  - `move` 250 ms: Find ⇄ Refine, the selection swap, a switch's sliding highlight, the progress bar becoming the button.
  - `flash` 350 ms: the play / pause flash (grows 1.2× as it fades), the length-limit pulse.
- **Two curves:** `--e-out` (`cubic-bezier(.2,.7,.2,1)`, nearly every move; also scripted moves via `Motion.ease`) and `--e-in` (`cubic-bezier(.4,0,.6,1)`, things tucking away).
- **Waits** that aren't motions (`MotionTokens.WAIT`, `Motion.wait(name)`): `play-hint` 2.5 s (the pane's play glyph after a pause), `end-runup` 1.5 s (Preview plays this much up to a let-go End), `one-letter` 3 s, `short-word` 1.5 s, `search-busy` 0.5 s, `search-slow` 5 s (search notes).
- Loaders and real-time progress are not tokens (spinners, the reading bar, the Done screen's progress, which eases over the time between updates, the shimmer on Refine's film while its cuts load).

## Screen changes

- Every screen change fades the new screen in (`screenIn` in the router, `base`). Nothing else moves between screens.
- Not on the first draw, not for a season chip on the same Show screen, not with reduced motion, and not when Chrome already showed its own preview of the screen behind on Android's back gesture (`hasUAVisualTransition` on the `popstate`), so the move isn't played twice.

## Find full screen

A deliberate way in or out (▶ Play clip, placing End in the opening flow, the Full screen button) **crossfades** the two layouts over `base`: the browser's own view transition (`document.startViewTransition`, `FindFull.swap`), so the old screen's picture fades out as the new layout fades in, nothing moving. The state changes in the tap (the preview's sound starts there, which iPhone needs); only the redraw waits a frame. Placing End switches to Refine once the crossfade has landed. **▶ Play clip keeps out of it** (faded over the pane's middle it read as the pane's play glyph): going out it's gone at once, coming in it fades in over the crossfade's last 40%. Not for Reset, Back, leaving the screen or a width change, and not with reduced motion or in a browser without view transitions: those change at once.

## Find ⇄ Refine

A shared-axis move (`slideModes`): the leaving card fades out (`quick`) moving 30 px toward the side it goes; the incoming one fades in (`move`) from 30 px on the other side, so the switch's left / right still reads (Find is on the left on wide screens too). Each card keeps its own tail, and the leaving one looks as it did at the tap until it's gone: a hidden Refine card measures 0 wide, so its grips, film and ticks aren't redrawn until it shows again (`tlBar`; checked by `tools/mode_switch_check.py`). The switch's orange slides across (`move`). Rows below the rough bar ease by any height it adds or takes away.

Quick clip's **Dialogue ⇄ Frames** uses the same move: the leaving view (a copy of its hint and list, where they were) fades out 30 px toward the side it goes, the new one fades in from 30 px on the other side (Dialogue is on the left); the header and the switch stay put.

## History screen

- **All · Movies · Shows:** no Loading flash, also from or to an empty list. The list on screen stays, dimmed (`quick`), until the new one is in; then the new one fades up (`base`): rows that were already there from the dim, new rows and what's under the list from nothing. Reduced motion: the list just changes.

## Dev panel (server owner only)

- **Settings → Dev panel** (under Admin settings, owner only) opens it. It stays on across screens and reloads until closed with ✕.
- **Open:** a dock at the bottom (↑ moves it to the top, ↓ back), at most 38% of the screen high, scrolling inside. Top row: `Dev panel`, ↑/↓, – (collapse), ✕ (close). Below, five folds, all closed to begin with; each remembers whether it's open (`folds` in `motionTuning`):
  - **Preview sound:** where the player is given the sound only up to End (`clip-screen.md` → Video preview → Sound at End) it reads **Sound trimmed at End** and the override does nothing. Otherwise (Safari before 17.1, or a preview that fell back to the one file): the sound lead in use (default / override; `clip-screen.md` → Preview → End) and a **Lead override** (seconds, 0.05 steps; 0 = the default; ↺ back). The default is **0.25 s**, **0.55 s on iPhone**. The sound still starts about that late after the picture: a lead only cleans up the end. (The lead isn't measured from the output's reported delay: that number can't be trusted over Bluetooth, and reading it can stutter playback.)
  - **Preview frames:** the frame log, with Clear and Copy. The title adds `· N marked` when frames are flagged.
  - **Layout:** for the Clip screen's fit: **Read** takes the numbers that decide whether the screen fits (browser, installed or tab, window and visual viewport, safe-area insets, the main box's and the Clip screen's sizes and scroll, the Export bar, `--dlist-h`, and each block in the column with the gap before it); **Copy** copies them (or shows them in a box to copy by hand).
  - **Snap zones** (`· on` while set): **Show** draws Refine's snapping while an edge is dragged: each point's zone (green; orange for the one the edge sits on, dashes where it lets go at 1.5 zones), the finger as a blue line, and a readout (`zone 12 · lets go at 18 px`, `magnet off` when it is, `on Cut` / `on Line`). **Zone**: its width in px for this browser while the panel is on (empty = shipped: 12). Checked by `tools/snap_zones_check.py`. **Speed** and **Pause** sliders set the flick guard for this browser while the panel is on, each with ↺ back to shipped: Speed, no new catch while the finger moves faster than this (0.05–2.00 px/ms, shipped 0.60); Pause, how long without a move counts as stopped, which always catches (20–300 ms, shipped 60).
  - **Test limits** (`· on` in the title while either is set): **Long-clip confirm** and **Max clip length**, in minutes (a number box, 0.5 steps, up to 120; 0 = off, the default), with the value as a time (`2:30`) or `Off` and ↺ to turn it off. While set and the panel is on, the owner's Clip screen and Quick clip behave as a user's would with those limits (the cap, its colour, the greyed Export, the preview's limit note, the confirm): sent as `test_max_seconds` / `test_confirm_seconds` on export and honoured for the owner only.
- **Collapsed:** a small `Dev` tab hanging from the top-right corner, above the headers' own row, `Dev · Test limits` while either is set.
- Values are kept in this browser only (`localStorage`, key `motionTuning`; anything else stored there is dropped on load). They're in effect **only while the panel is on** and the owner is signed in: ✕ drops them (the values wait for the panel to reopen), and anyone else signed in on that browser gets none of them. **Reset all** (at the bottom) clears the test limits, the lead override and the snap settings; the folds and the dock stay as they are.
