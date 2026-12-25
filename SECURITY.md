# Security

Media Clips is meant to sit on the internet behind a reverse proxy, with a sign-in, so security problems are taken seriously.

## Reporting a problem

Report it privately through GitHub: **Security → Report a vulnerability** on this repository ([direct link](https://github.com/iodize1006/media-clips/security/advisories/new)). Please don't open a public issue, discussion or post for it until a fix is out.

Helpful to include:

- what an attacker can do, and what they need first (signed in as a user, on the local network, nothing at all);
- steps to reproduce, or a proof of concept;
- the version (the grey line at the bottom of the settings panel) and your setup (reverse proxy, how it's reached).

This is a spare-time project with one maintainer: expect a first reply within about a week. Once a problem is confirmed, it's fixed in a new release and credited in the release notes, unless you'd rather not be named.

## Supported versions

Only the latest release gets security fixes.

## What counts

In scope, for example:

- getting in without signing in, or as another user;
- a user reaching what only the server owner should (`/admin`, the vault, other users' clips or history);
- reading or running anything on the server through the app (files outside the media server's libraries, commands);
- leaking tokens, API keys or file paths to users.

Out of scope:

- problems that need the server owner's own account, `media-clips.env` or shell;
- the media server, Tautulli or the reverse proxy themselves (report those to their projects);
- running it without HTTPS on the open internet;
- denial of service by sheer request volume (rate limiting is the reverse proxy's job).
