# Developing Media Clips

## Layout

- `app.py`: the shell of the FastAPI app: start-up, the error handlers, the sign-in guard and body limit, the routers in order, the page's static files. The rest of the web app is in `web/` (below, "Where the server code is").
- `servers/` is the only code that talks to a media server or to Tautulli (`test_servers_only` checks it). The rest of the app asks it: `MS.item(id)`, `MS.sessions()`, `MS.plays(...)`.
- The other root `*.py` files are the app's modules: `clipper.py` (ffmpeg exports), `gif.py`, `cuts.py` (shot cuts), `indexer.py` / `ingest.py` / `index_db.py` / `search.py` (the dialogue index), `worker.py` (background reading), `pgs.py` / `vobsub.py` (image subtitles), `listen.py` (Whisper; `listen_child.py` runs the model in its own low-priority process), `settings.py`, `auth.py`, and so on.
- `static/`: the page, with no build step. `index.html` is a shell; `app.css` and the ES modules in `static/js/` (the Clip screen in `static/js/clip/`). How the modules load and share state: `docs/spec/page-code.md`.
- `docs/spec/`: how each part works now, one file per area. `CHANGELOG.md`: release notes.
- `tests/`: unit tests (`tests/test_*.py`), fixtures in `tests/testdata/`.
- `tools/`: server-side scripts and the dev tools (`tools/README.md`).
- `deploy/`: compose and `media-clips.env` examples, a reverse-proxy example.

## Where the server code is

The web app's code is in `web/`. Each file imports only files above it in this list, and none imports `app`:

| File | What it holds |
|---|---|
| `web/common.py` | constants (`RECORDS_DIR`, `SERVER_NAME`…), the one `log`, the log file, `scrub`, error reports, shared formatting |
| `web/variant.py` | a second copy's own name and icon (`APP_VARIANT`) |
| `web/access.py` | `account`, `is_admin`, `granted` / `may_see` (image grants), public paths, `client_ip`, the access re-check |
| `web/plex.py` | `_plex_json`, the item cache (`_get_item`), the metadata cache (`_metas`, `_leaves`), Plex search, missing-file checks |
| `web/titles.py` | the title list and title search |
| `web/library.py` | library rows as an account sees them: Tautulli watched state, spoilers, jumps, furthest-watched |
| `web/indexwork.py` | the one dialogue-index worker (`_worker`) and its start-up jobs |
| `web/readopen.py` | read on open (with `/api/image-read`, `/api/sub-lines`) |
| `web/previews.py` | video previews, shot cuts, stills (with their routes) |
| `web/jobs.py` | the encode queue (`Jobs`, `_jobs`), clip request models, records, temporary-clip expiry |
| `web/dialogue.py` | dialogue search results: moments, versions, neighbours, coverage |
| `web/api_signin.py` … `web/api_admin.py` | the routes, one file per area: sign-in, play, clips, search, library, system (health, hardware), admin index, admin |

Rules for this code:
- Another file's name is used through its module, `from web import plex as PX` then `PX._get_item(...)`, never `from web.plex import _get_item`: tests and the mock server replace names at run time (`app.PX._plex_json = fake`), and a copied name wouldn't follow.
- Tests and tools reach a name through `app`: `app.PX._get_item`, `mock.patch.object(app.JB, "_jobs")`. `app.py` keeps no moved name itself, so a test patching `app._jobs` fails loudly.
- A new route goes in its area's `api_*.py` (`@router.get`); `app.py` includes the routers in the order Starlette should try them.

## Running it

Docker is the supported way: `docker build -t media-clips:local .`, then `deploy/compose.example.yml` with `image: media-clips:local` and `deploy/media-clips.env`, set up as the README's Install section says; every variable is in `docs/environment.md`.

For page work without a media server, `python3 tools/mock_server.py` runs the real app against a fake Plex and Tautulli on port 8765, with generated media. Every request there is the server owner's: the mock replaces the session lookup (`auth.session_user`) itself. The app has no setting or switch that turns sign-in off; tests do the same through `tests/as_owner.py`, and tests of sign-in itself put the real lookup back (`as_owner.REAL`). Neither file is in the image.

## Tests

The machine needs ffmpeg/ffprobe and Tesseract with its English model (the tests make and read real media).

```
pip install -r requirements-dev.txt -c constraints.txt
python3 tools/run_tests.py          # the whole suite; names every skip
python3 tools/run_tests.py test_search   # one file (or: python3 -m unittest discover -s tests -p test_search.py)
```

`--strict` fails on any skip. The tests aren't in the image: run them in a checkout.

The page checks in `tools/` (Playwright) run against the mock server: start `python3 tools/mock_server.py`, then e.g. `python3 tools/overflow_check.py`.

## Lint

```
ruff check .
npx eslint@9 static/js
```

Both are in CI (`.github/workflows/ci.yml`) with the unit suite.

## Conventions

- A behaviour change updates its `docs/spec/` file (current behaviour only).
- Page modules: each file's first import is the file before it (`// load order`); another module's variable changes only through a setter in its own file.
- Words: in the code, **share** (the share folder, `SHARE_CODEC`, a job's `share` flag, `Jobs.held`) means a **temporary clip**, the screen's word. Settings keys and `media-clips.env` names follow the screen's labels (`docs/spec/settings.md`).
- UI copy is terse and impersonal, names the connected media server rather than "Plex", and asks no questions.

## Releasing

`.github/workflows/image.yml` builds the image. A tag that matches `VERSION` (`v1.0.1`) publishes `:1.0.1`, `:1.0`, `:1` and `:latest`. **Actions → Image → Run workflow** publishes a test build as `media-clips-test:latest` instead. Either way the image has to start before it's published.
