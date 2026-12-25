# Media Clips: rules for AI coding assistants

Media Clips was built with heavy help from AI coding assistants. This file gives an assistant the rules the codebase follows. They apply to human contributors too; `DEVELOPING.md` has the full layout.

## The project

A self-hosted web app that cuts video clips and GIFs from a Plex library with ffmpeg, with dialogue search across the library. A FastAPI server (`app.py` and `web/`, the app's modules at the root) and a front end with no build step (`static/index.html`, `static/app.css`, ES modules in `static/js/`). It runs in one Docker container and is used mostly from phones.

## Server code

- `app.py` is only the shell: start-up, error handlers, the sign-in guard, the routers in order. Routes live in `web/api_*.py`, one file per area.
- Each `web/` file imports only files above it in `DEVELOPING.md`'s list and none imports `app`.
- Use another file's names through its module (`from web import plex as PX`, then `PX._get_item(...)`), never `from web.plex import _get_item`. Tests and the mock server replace names at run time, and a copied name wouldn't follow.
- Sign-in is always on. Don't add a setting or switch that turns it off; tests and the mock server replace the session lookup themselves (`tests/as_owner.py`).

## Page code

- Each module's first import is the module before it in the load order, marked `// load order`. A new module goes into that chain and gets a `modulepreload` line in `index.html`. Details: `docs/spec/page-code.md`.
- Another module's variable changes only through a setter in its own file (imported bindings are read-only).
- Headless checks reach page code by dynamic import (`await import('/js/…')`); page names aren't globals.

## Docs go in the same commit as the code

A commit that changes behaviour updates the matching file in `docs/spec/` so it describes how things work **now** (current behaviour, not history), and adds a line to `CHANGELOG.md` under Unreleased when users would notice.

## Tests and checks

- Unit tests are in `tests/`. Install with `pip install -r requirements-dev.txt -c constraints.txt`; run one file with `python3 tools/run_tests.py test_<name>`, the whole suite with `python3 tools/run_tests.py` (it names every skip). The machine needs ffmpeg, ffprobe and Tesseract with its English model.
- Run the tests a change touches while working, and the whole suite before a pull request.
- UI work: check the page headless against the mock server (`python3 tools/mock_server.py`, then the Playwright checks in `tools/`).
- Lint: `ruff check .` and `npx eslint@9 static/js`. CI runs both with the unit suite.
- Say what couldn't be tested: real phone timing, a particular GPU, a real media library.

## Bugs

Find the root cause before fixing. A fix that hides a symptom (a longer timeout, a retry, a special case for one device) needs a reason it's the right fix, not just one that works on the machine at hand.

## Commit messages and comments

- Commit messages say what changed and why, in plain words, for someone who won't read the diff.
- Comments and docstrings describe the code and why it is the way it is. Leave out who asked for something, when, and the conversation that led to it.
- No real film or show titles, and no real lines of dialogue, in tests, comments or docs. Use made-up ones that keep the tricky part (an `&`, a colon, a year).

## UI copy

- Terse and impersonal, like a tool: "Tap where clip starts", not "Tap roughly where your clip starts".
- No questions in prompts: a statement plus an action button ("This is a long clip (12:32)" + "Export anyway").
- No query syntax or power-user hints in the UI.
- The accent colour goes on the safe choice; grey on choices that remove protections.
- Settings have no "Reset to default" buttons; the recommended value goes in the description.
- Name the connected media server; don't hard-code "Plex" in copy.

## Motion

Animation timings live in `static/js/devpanel.js` and `docs/spec/motion.md`. Don't retune them as part of feature work.
