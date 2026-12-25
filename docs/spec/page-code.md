# Media Clips — Spec: the page's code

How the main page's front-end code is laid out. No build step: the browser loads the files as they are. `/admin` is one file, `static/admin.html`.

## Files

`static/index.html` holds the page's shell only: `<head>`, the stylesheet link, a `modulepreload` line per module, and `<script type="module" src="/js/main.js">`.

|File|What's in it|
|---|---|
|`app.css`|All the page's styles|
|`js/core.js`|Speech-bubble pop-ups, the action bubble, bottom sheets and their Back step, API errors|
|`js/expand.js`|Expand view|
|`js/trackpick.js`|The track picker sheet|
|`js/usage.js`|Usage and error reports for `/admin`|
|`js/account.js`|Who is signed in, Sign in with Plex, the avatar button|
|`js/util.js`|API calls, time and language formatting, settings kept in this browser|
|`js/devpanel.js`|Animation durations and the owner's Dev panel|
|`js/shared.js`|Helpers shared by several screens: motion, dialogue cuts, spoilers, limits, icons|
|`js/search.js`|Search and the Mark as seen sheet|
|`js/history.js`|History (home): recent plays, Now playing, Recent clips|
|`js/ui.js`|Text matching, icons, keyboard-aware scrolling, the iPhone page lock under sheets (`PageLock`), segmented switches|
|`js/clip/clip.js`|The Clip screen: its state (`st`, `el`), opening it, its layout|
|`js/clip/tracks.js`|Audio and subtitle tracks|
|`js/clip/preview.js`|The preview pane|
|`js/clip/export.js`|Attribution, resolution, GIF, captions, Export|
|`js/clip/range.js`|Start and End, the pinned Export bar, length limits|
|`js/clip/refine.js`|Refine: snap points, the film strip, the rough bar, the tiles|
|`js/clip/find.js`|Find: dialogue tracks, the dialogue search sheet, read on open|
|`js/clip/frames.js`|Find: the frames view and Find full screen|
|`js/clip/lines.js`|Find: the lines view (wiring, list, box, tapping, dragging), stills|
|`js/stills.js`|Full-quality stills|
|`js/quick.js`|Quick clip|
|`js/done.js`|The Done screen|
|`js/show.js`|The Show screen|
|`js/settings.js`|Settings (the gear)|
|`js/main.js`|Start-up: routes, Back handling, the exit guard (the page's entry)|

## Rules

- **Load order.** Each file's first import, marked `// load order`, is the file before it in the table above. The browser runs a file's imports first, so the files always run in that one order. Code that runs as the page loads (listeners added at start-up, among others) depends on that order. A new file goes into the chain: its first import is the file before it, and the file after it imports it first.
- **A new file** also needs its `<link rel="modulepreload">` line in `index.html`. Without it the page still works, but it fetches the modules one import level at a time.
- **Changing another file's variable.** An imported variable is read-only. When a variable is set from other files, it gets a setter beside it in its own file: `setAdjusting` (`core.js`), `setLeave` and `setLastHash` (`main.js`). Reading an imported variable always gives its current value.
- **Signed out.** `/app.css` and `/js/…` are public (`web/access.py` → `PUBLIC_PATHS` / `PUBLIC_PREFIXES`), like `index.html`: the sign-in screen is drawn by them. A sign-in code the server fails to give is asked for again by itself (after 5 s, 15 s, then every minute) and on a tap of Sign in with Plex. A path no browser sends (a leftover `%`-escape, a backslash, an empty, `.` or `..` segment, a trailing slash) gets 404 before the public check, so `/js/../admin.html` or `/js%252f…/../admin.html` can't be read as public. On plain HTTP (anything but localhost) the sign-in screen shows `Sign-in needs HTTPS. Open this server through its HTTPS address.` and makes no PIN: browsers drop the secure sign-in cookie there. **Sign out** reloads the page, and so does a sign-in by a different account on the same page, so nothing the page kept for the last person (History, search, the title cache) shows to the next.
- **Caching.** Every static file is served `Cache-Control: no-cache`: the browser keeps its copy but checks it each time (a 304 when unchanged). After an update, a phone never mixes a new `index.html` with old modules.
- **Compression.** The page's files (over 1 KB) go gzipped to a browser that accepts it (`GZipMiddleware` on the static mount only): about 0.34 MB instead of 1.07 MB on a first visit. API answers and media aren't compressed by the app.
- **A page file that fails to load** (or page files that haven't all loaded and run 15 s in; a slow first answer from the server never shows it): `index.html` shows `Couldn't load the app.` with **Reload** in place of a blank screen (the module script's `onerror`, and a timer). The app's first screen draws over it.
- **Listeners on `document` or `window` for one Clip screen** go through `onScreen(target, type, fn)` (`clip/clip.js`): the screen's leave hook takes them off, so no visit's screen stays in memory (`tools/clip_leak_check.py`). Listeners added once at start-up that check `st` (as in `range.js`) need no hook.
- **Sheets on `<body>`** (outside `#app`) close in their screen's leave hook as well as on a hash change: the sign-in screen after a 401 swaps the screen and runs its leave without one. `SeenSheet.drop()`, `OptSheet.drop()` and `DSheet.drop()` close without a redraw and without touching history.
- **API error text** (`util.js` → `api`): no answer at all reads `No connection.` when the browser is offline, else `Can't reach Media Clips. Reload the page; the login may have expired.`; a 502–504 that isn't JSON (a proxy in front, the app down or restarting) reads `Media Clips isn't answering (502). Try again in a moment.`; any other non-JSON failure `Server error <status>`.
- **Headless checks** reach a module from the page with a dynamic import, e.g. `(await import('/js/devpanel.js')).FrameLog`. Page names aren't globals.
- **Scroll boxes.** History and search, the Done screen and the Clip screen scroll in their own box, `main` (`main.home`, `main.donebox`, `main.clipbox`, set by `HomeScroll.on(cls)` in `history.js`); the page itself never scrolls there, so a browser tab's address bar stays put. On the Clip screen, code that reads or moves the screen's scroll uses `core.js`'s `boxed()`, `pageTo()`, `pageH()` and `pageTop(rect)`, which work on the box there and on the page elsewhere; a listener for its scroll needs `capture: true` on `window` (a box's scroll doesn't bubble). Things placed on the screen's scroll (Refine's step arrows) go inside the box (`main.clipbox` is positioned), not in `body`.
- **Error reports** name the module and line (e.g. `lines.js:#:#`), so `/admin` → Problems groups them by file.

## Long press

The app's text and pictures aren't document text: selection and iOS's press-and-hold menu (Copy, Look Up, Save to Photos, the magnifier) are off for the whole page (`body` in `app.css`), and after a touch press the browser's context menu is cancelled (`main.js`; Chrome on Android has no CSS switch for its image menu). Left on: fields (`input`, `textarea`, `[contenteditable]`), the Done screen's Text and File rows and folder line (`.dtext`, `.dfile`, `.fname`), and a mouse's right click. A new place where text should be selectable goes in both lists: `app.css`'s and `main.js`'s `contextmenu` check. `tools/long_press_check.py`.
