# Media Clips docs

How each part of Media Clips works today. Setup and requirements are in the main `README.md`; working on the code is in `DEVELOPING.md`.

## How it works

| File | What's in it |
|---|---|
| `spec/history-and-library.md` | History, Now playing, Recent clips, the Show screen, how a play's tracks are matched |
| `spec/search.md` | The one search box: titles and dialogue, spoiler rules, opening a line |
| `spec/clip-screen.md` | The Clip screen: Find, Refine, the film strip, snap points, the preview, Clip options, Export |
| `spec/dialogue-mode.md` | Find: picking the dialogue track, reading subtitles, the lines view, search inside a title |
| `spec/done-screen.md` | The Done screen: Share, Download, Keep in vault, Make smaller, Adjust clip, temporary clips and expiry |
| `spec/output.md` | Folders, file names, metadata, encoding (GPU and CPU), HDR, GIFs, an optional photo-library setup |
| `spec/attribution.md` | The attribution text drawn on exported clips |
| `environment.md` | Every variable `media-clips.env` can set |
| `spec/settings.md` | User settings (the gear) and the admin page |
| `spec/motion.md` | Animation timings and reduced motion |
| `spec/page-code.md` | The page's code: modules, load order, caching, rules for new files |

Some parts are documented in their module's docstring instead:

| Module | What it covers |
|---|---|
| `../index_db.py` | The dialogue index's database |
| `../ingest.py`, `../indexer.py` | Which subtitle tracks are read and how they're labelled |
| `../search.py`, `../vocab.py` | Dialogue matching and ranking, typo correction |
| `../spoilers.py` | Spoiler rules against each user's watch history |
| `../pgs.py`, `../vobsub.py` | Reading Blu-ray (PGS) and DVD (VobSub) subtitles with OCR |
| `../listen.py` | Matching subtitles to dubbed audio by listening (Whisper) |
| `../cuts.py` | Shot-change detection for snap points and GIF edges |
| `../gif.py` | GIF size, palette and captions |
| `../encoders.py` | Picking an encoder and translating quality per encoder |

## Roadmap

Versions follow semantic versioning, judged by what an upgrade asks of someone running the container: **major** when the compose file, `media-clips.env` or database must change in a way that can't be rolled back; **minor** for new features that only need the new image; **patch** for fixes.

The main [`README.md`](../README.md#limitations-and-roadmap) has the full list of what's planned, what could change if people ask, and what's out of scope. In versions, the two planned items are:

- **1.0: first public release.** Plex and Tautulli are both required.
- **Next (1.x): Plex without Tautulli.** A media-server layer with Plex behind it, so Tautulli becomes optional. Where play history comes from without Tautulli is still open.
- **After that (likely 2.0): Jellyfin**, with no Plex or Tautulli: Quick Connect sign-in, watched state, trickplay for frames, sessions for Now playing.

Bugs and smaller ideas are tracked as [GitHub issues](https://github.com/iodize1006/media-clips/issues).
