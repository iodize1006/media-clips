# Contributing

Media Clips is a spare-time project with one maintainer. Bug reports, ideas and small fixes are all welcome. Here's how to make them easy to take in.

## Issues first

- **Bugs:** open an issue with the bug report form. The diagnostics file from `/admin` saves a lot of back and forth.
- **Ideas:** open an issue with the feature request form, after checking the README's Limitations and Roadmap. Some things are out of scope on purpose (watching in the app, joining clips, editing-grade output).
- **Security problems:** never in a public issue. See [SECURITY.md](SECURITY.md).

## Pull requests

- **Open an issue before any change bigger than a small fix**, and wait for a go. A pull request that arrives without one may be closed without review, however good the code, because every change has to fit how the app works and be maintained afterwards.
- Small fixes (a typo, a clear one-line bug, a broken link) can come straight as a pull request.
- One change per pull request, with a description of what it fixes and how you tested it.
- AI-assisted code is fine (most of this app was written that way), as long as you've read it, tested it and can answer questions about it.

## Working on the code

[DEVELOPING.md](DEVELOPING.md) covers the layout, running it locally (including a mock server with no media server needed), and the code rules.

Before opening a pull request:

- run the tests: `pip install -r requirements-dev.txt`, then `python3 tools/run_tests.py` (or `python3 tools/run_tests.py test_<name>` for one file);
- add or update a test for what you changed;
- update the matching file in `docs/spec/` if behaviour changed: the specs describe how things work now.

UI text follows a few rules: short and impersonal, like a tool ("Tap where clip starts"); no questions in prompts (a statement plus a button); no hard-coded "Plex" (name the connected media server); no query syntax or power-user hints.

## License

Media Clips is licensed under the [GNU AGPL-3.0](LICENSE). By contributing, you agree that your contribution is licensed under it too.
