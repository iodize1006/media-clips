# Media Clips

Mobile-first clip and GIF creation from your Plex server, with spoiler-filtered dialogue search.

<p align="center">
  <img src="/docs/media/hero.gif" width="300" alt="Typing part of a movie line, picking the match, previewing the clip and exporting it on a phone">
  <br>
  <em>Real time, uncut.</em>
</p>

**Why:** got tired of relying on random YouTube uploads and Giphy for sharing my favorite media moments in person and reaction GIFs in group chats.

> [!NOTE]
> **All code was written by AI (Claude).** Design decisions, requirements, and validation by me. How it was tested: [AI Usage Disclosure](#ai-usage-disclosure).

## Features

### Dialogue Index
- Opt-in background task combs your whole library and turns all subtitle files into a searchable dialogue database (without it, dialogue is read upon opening)
- Converts image subs (PGS and VobSub) to plain text via OCR through [Tesseract](https://github.com/tesseract-ocr/tesseract) (can be turned off by server admin)
- Dialogue track matching for files with multiple dubs (opt-in through optional pinned [whisper model](https://github.com/SYSTRAN/faster-whisper) download)

### Search/Browse
- Search by movie/show/episode title or (if enabled by server admin) library-wide dialogue search, spoiler filtered per user by watch history
- Browse by preview frames (Plex's timeline preview thumbnails, if enabled) when there's no dialogue
- Select from recent watch history
- Quickly clip from one of your ongoing streams

<p align="center">
  <img src="/docs/media/spoilers.gif" width="280" alt="Search results with unwatched lines hidden, then shown masked, then one revealed">
  <br>
  <em>Dialogue search is spoiler filtered based on your watch history.</em>
</p>

### Editing
- Custom GIF captions
- Automatic (but configurable) cut and dialogue line snapping for quick editing
- Editing preview video (watch before full render export)

<table align="center">
  <tr>
    <td align="center"><img src="/docs/media/refine.gif" width="280" alt="Dragging a clip's start, snapping to shot cuts and to a line of dialogue"></td>
    <td align="center"><img src="/docs/media/gif-caption.gif" width="280" alt="Switching a clip to GIF and rewriting its caption"></td>
  </tr>
  <tr>
    <td align="center"><em>Edges snap to cuts and dialogue lines.</em></td>
    <td align="center"><em>Custom GIF captions.</em></td>
  </tr>
</table>

### Export and Sharing
- Output MP4s or GIFs with direct file download or file share (on supported browsers)
- File size warnings for MMS, Discord, and RCS/iMessage (with option to re-export videos to fit specific platform size limitations)
- Automatic hardware accelerated decode and encode (tested support for Intel, AMD, and NVIDIA) with CPU fallback
- HDR → SDR tone-mapping
- Optional subtitle burn in and attribution overlay (title, year/episode, timestamp)

### Other
- Multi-user support with custom per-user limits (uses [Plex authentication](https://developer.plex.tv/pms/#section/API-Info/Authenticating-with-Plex) similar to [Seerr](https://github.com/seerr-team/seerr))
- Mobile-first design with expanded support for widescreen layouts (foldable phone/desktop)
- Tested on Android (Chrome, Firefox) and iPhone (Safari)

<p align="center">
  <img src="/docs/media/widescreen-frames.png" width="700" alt="The widescreen layout: a grid of the film's frames on the left, preview and trimming on the right">
  <br>
  <em>Widescreen layout, find a scene by timeline preview frames instead of dialogue.</em>
</p>

## Limitations and Roadmap

### Known Limitations
- Dolby Vision profile 5 files not supported
- Docker Desktop on Windows: GPU acceleration is NVIDIA only due to WSL 2 GPU bridge (Intel/AMD fall back to the CPU on Windows)

### Project Scope Decisions
- NOT a full video player client
- NOT a full non-linear editor (one range at a time and only for files on the media server)
- NO dedicated app installation (installable web app PWA only. Installing and out of home network access require HTTPS)

### Limitations Open to Change
*Can reassess if requested.*
- subdomain only, no subfolder setups
- managed Plex Home profiles (no email or password of their own) can't sign in as themselves
- OCR for English only
- without Tautulli, History comes from Plex: one row per title at its latest viewing, and titles stopped within the first ten minutes or so can be missing (Plex doesn't record them). With Tautulli it has every play, with the tracks it used

### Planned
- Support for Jellyfin

## AI Usage Disclosure
All code was written by Claude. Design decisions, requirements, and validation by me.

**Why didn't you write the code?**

I currently lack the expertise and experience to take on a project of this scale by myself.

**How was QA handled with AI coding the app?**
- tested on my hardware (home server/desktop/laptop/Android/iPhone).
- a dedicated QA pass before release (1.0)
- separate review passes by agents that didn't write the code on each major code change (including two security reviews)
- an automated test suite
- a NAS-sized test limiting the container to 2 CPUs and 2 GB on my hardware

## FAQ
**Why did you start this project?**

I wanted this functionality for myself and couldn't find a program that met my needs. I also wanted to better understand app development and design.

**Why share this project publicly?**

I feel like this is an app that people would genuinely benefit from using and I want the experience of following a project all the way through to public release.

This is my first publicly shared application so feel free to share criticism and feedback with me on the project (preferably kindly).

**Is this a beta?**

No. 1.0 is a stable release, not a beta. I worked on this privately for about 2.5 months and am only sharing it now that I have hit 1.0 and am confident in its usability, stability, and feature set. Bug reports are welcome in Issues.

**Do you plan on supporting this project long term?**

I have some items on the roadmap that I want to add before I would consider the project "complete", but this is all done in my free time as a hobby. So yes, I plan to support this project to the extent that I am able given those parameters.

## Similar Projects

There are a lot of other projects in this space, so if Media Clips doesn't fit what you are looking for, one of these might (as of December 2026). I have not used any of them myself so their inclusion here is not an endorsement, and I have not knowingly used any of their code or ideas. Plenty of fish in the sea.

| Project | Compatibility | Use Case |
|---|---|---|
| [Cliparr](https://github.com/TechSquidTV/Cliparr) | Plex, Jellyfin, local files | A timeline editor with cropping that exports in your browser instead of on your server |
| [meme-arr](https://github.com/memearr/meme-arr) | Plex, Jellyfin | Meme tools: fonts, overlays, motion, and joining up to 20 clips |
| [Plexiac](https://github.com/WPTK/Plexiac) | Plex | Captioned stills and comic strips as well as short clips, on a home network with no login |
| [QuoteGIFr for Plex](https://github.com/Tempest3/QuoteGIFr-Plex) | Plex | Quote search to GIF, MP4 or WebP, with links published to Cloudflare |
| [Clipmark](https://github.com/Reggio-Digital/clipmark) | Plex | GIF maker with GIPHY upload |
| [say-the-line](https://github.com/alex-colleran/say-the-line) | Jellyfin | Dialogue search and supercuts |

What Media Clips focuses on:
- **Spoilers:** search results follow each user's own watch history.
- **Blu-ray and DVD subtitles:** image-based subtitles are read with OCR, so those titles are searchable too.
- **Starting from what you watched:** your history and what's playing now, not only search.
- **Clean cuts:** edges snap to shot cuts and dialogue lines.
- **Sharing a server:** users sign in with their own Plex account, with limits you set.

## Requirements

### Software
- [Plex](https://www.plex.tv)
- [Tautulli](https://tautulli.com) (optional, for a fuller History)
- [Docker/Docker Compose](https://docs.docker.com/compose/install/)

### Hardware
- x86-64 architecture only
- 2 CPU cores (minimum)
- RAM: 2 GB (minimum) | 4 GB (recommended for simultaneous user exports)
- GPU/iGPU strongly recommended for preview rendering while editing

### Storage
- dialogue index: ~130 MB for every 1000 movies and episodes
	- dialogue index processing space: up to ~1 GB temporary space in `/config` while large image-based subtitles (PGS/VobSub) are read
- optional [Whisper model](https://github.com/SYSTRAN/faster-whisper) for track matching: ~480 MB

## Install

Media Clips runs as one Docker container next to Plex.

### Before you start

You'll need:
- Your Plex server's address and a [Plex token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/)
- Your own Plex account ID, which becomes the server owner's. Leave it empty the first time: Media Clips doesn't start, and `docker logs media-clips` names the number. Put it in and run `docker compose up -d media-clips` again (a restart alone doesn't read the file again).
- The path where Plex sees your media (the folders in your Plex libraries)
- Optional: Tautulli's address and API key (Tautulli → Settings → Web Interface → API key)

### 1. Create the folders

The container never runs as root. Before the first start, create the folders it writes to, in the folder with your compose file, as the user it will run as (1000:1000 by default):

```
mkdir -p media-clips/config media-clips/share
```

A file manager works too, signed in as that user. If Docker creates the folders instead, they're owned by root and Media Clips stops at start with a message naming the folder.

### 2. Compose file

Media Clips has to be on the same Docker network as Plex (and Tautulli, if you use it). Pick one:

- **Add it to Plex's compose file** (simplest): paste the `media-clips:` block from [`deploy/compose.example.yml`](deploy/compose.example.yml) under that file's existing `services:` line, not a second one. If the file names its network, uncomment `networks:` in the block and put that name there.
- **Give it its own compose file:** copy the whole example, uncomment both `networks:` parts, and put in Plex's network (`docker network ls` lists them).

The image is `ghcr.io/iodize1006/media-clips:1`, for regular PCs and servers (amd64): `:1` gets every 1.x update, and never a version that needs changes to your setup. To choose when you update, name the exact version instead (`:1.1.0`). To build it yourself instead, clone this repository, run `docker build -t media-clips:local .` in it, and put `image: media-clips:local` in the compose file.

Then edit:

- **`user:`** the owner of your media files (`id -u` and `id -g`).
- **`TZ`** your time zone.
- **The media volumes: mount each library folder at the same path Plex sees it.** Media Clips opens files by the paths Plex reports, so if Plex sees `/data/media`, mount it at `/data/media`. More than one folder (a 4K library, a second disk) is one line each, and there's nothing else to set: Media Clips reads the folder list from Plex. Clips come only from Plex's movie and show libraries, and `/admin` names any library folder that isn't mounted. Read-only (`:ro`) is recommended.
- **GPU** (pick one):
  - Intel or AMD: keep `devices: /dev/dri`, and set `group_add` to your host's render group number. `getent group render | cut -d: -f3` prints it; the line takes only the number, in quotes (`- "110"`).
  - NVIDIA: install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html), uncomment the `deploy:` block, and remove `devices` and `group_add`.
  - No GPU: remove `devices` and `group_add`. Exports run on the CPU.
- **Optional vault:** uncomment the `/clips` volume to let the server owner keep clips for good. Without it, Keep in vault is hidden.

### 3. `media-clips.env`

Copy [`deploy/media-clips.env`](deploy/media-clips.env), Media Clips' own env file, next to your compose file and fill in:

- `PLEX_URL`, `PLEX_TOKEN`
- `OWNER_PLEX_ID`
- `TAUTULLI_URL`, `TAUTULLI_API_KEY`: optional, both or neither. They can be added later

The addresses are as the container reaches them: the container name and the app's own port on the same Docker network (`http://plex:32400`, `http://tautulli:8181`), not a port you mapped on the host; otherwise the server's IP and the port you open in a browser. Optional variables are listed in [`docs/environment.md`](docs/environment.md); day-to-day settings live on the `/admin` page.

### 4. Start it

```
docker compose up -d media-clips
docker logs media-clips
```

If something is missing, the page shows **Media Clips can't start** with the reason, and the log has the same line.

### 5. Reach it

Pick one.

**On your own network.** Uncomment `ports: - "2547:2547"` and open `http://<server-ip>:2547`. Over plain HTTP it works in a browser, but phones can't install it or use the Share button. If sign-in says it needs HTTPS from outside your network while you're at home, your browser reached the server by its public IPv6 address: open it by its local IPv4 address instead (`http://192.168.x.x:2547`). If the port is taken, change the left number (`"2548:2547"`) and open `:2548`.

**Tailscale.** For you and your own devices, anywhere. Publish the port as above and use [Tailscale Serve](https://tailscale.com/kb/1312/serve) to give it an HTTPS address inside your tailnet. Installing and Share work. Anyone else would have to join your tailnet.

**Reverse proxy.** For users outside your home. Give Media Clips its own subdomain (`clips.example.com`); a subfolder (`example.com/clips`) isn't supported. The proxy goes on the same Docker network and points at `media-clips:2547`; no `ports:` needed.

- **SWAG:** copy [`deploy/clips.subdomain.conf`](deploy/clips.subdomain.conf) into SWAG's `proxy-confs` folder and restart SWAG.
- **Nginx Proxy Manager:** a proxy host for your subdomain, forwarding to `media-clips` port `2547` over `http`, with an SSL certificate.
- **Caddy:** `clips.example.com { reverse_proxy media-clips:2547 }`
- **Traefik, Cloudflare Tunnel:** work as shipped.
- **HAProxy, Apache, Synology:** add `X-Forwarded-Proto` (and the client address) yourself; without it, sign-in is refused and says which header is missing.

Only SWAG has been tested; the others are expected to work from their documentation.

**Never forward port 2547 to the internet.** It has no HTTPS, and Media Clips refuses plain-HTTP sign-ins from outside your network.

### 6. First run

Sign in with Plex as the server owner, then open the gear → **Admin settings**. The **Set up** card at the top asks three things:

- **Library-wide dialogue search:** reads every title's subtitles once in the background, so dialogue search covers the whole library. **Estimate** tells you how long that takes first.
- **Match subtitles to audio** (optional): pairs dubbed audio tracks with their own subtitles by listening. Downloads a 480 MB speech model.
- **User limits:** resolution, clip length and temporary clips for everyone you share with.

You can change these later: the switches on **Background tasks**' *Reading subtitles* (dialogue search) and *Listening* (matching) lines, and **User management → Default limits**. Fine-tuning (image subtitles, running during playback) is in **Background tasks → Task settings**.

Anyone your Plex server is shared with can now sign in with their own Plex account.

### Updating

```
docker compose pull media-clips && docker compose up -d media-clips
```

## Support

- **Bugs and ideas:** [Issues](https://github.com/iodize1006/media-clips/issues/new/choose)
- **Questions and setup help:** [Discussions](https://github.com/iodize1006/media-clips/discussions/categories/q-a)
- **Security problems:** report them privately through [GitHub's advisory form](https://github.com/iodize1006/media-clips/security/advisories/new), not in an issue

## Privacy

- **Everything stays on your server.** No telemetry; nothing is sent to the developer. The only outside connections are to plex.tv (sign-in, who your server is shared with, users' watch state, and whose token `PLEX_TOKEN` is) and, only if you switch on Match subtitles to audio, Hugging Face to download the speech model.
- **Users sign in on Plex's own page.** Their Plex token is used once, to confirm they can see your server, then dropped. It's never stored. Sign-ins end after 30 days.
- **Users see only their own history and clips.** Spoiler filtering reads each user's watch state from your Plex server.
- **Users' clips are temporary** and deleted when they expire (24 hours by default). Only the server owner can keep clips.
- **Nothing is written back to Plex:** no watch marks, no resume points.
- **The server owner can see** the export queue, error reports (kept 90 days, with the steps that led to each error), and, only if switched on, usage stats (screens and buttons used; never typed text or search queries).

## Credits

Media Clips is built on:

- [FFmpeg](https://ffmpeg.org): decoding, encoding, tone-mapping
- [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) with its [best English model](https://github.com/tesseract-ocr/tessdata_best): reading image subtitles
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and [CTranslate2](https://github.com/OpenNMT/CTranslate2), running OpenAI's [Whisper](https://github.com/openai/whisper) model, with [Silero VAD](https://github.com/snakers4/silero-vad): matching subtitles to dubbed audio
- [FastAPI](https://github.com/fastapi/fastapi), [Starlette](https://github.com/Kludex/starlette) and [Uvicorn](https://github.com/encode/uvicorn): the web server
- [Pillow](https://github.com/python-pillow/Pillow) and [PyAV](https://github.com/PyAV-Org/PyAV): image and audio handling
- [Anton](https://github.com/googlefonts/AntonFont) (GIF captions) and [DejaVu](https://dejavu-fonts.github.io) (attribution) fonts

The full list, with licences, is in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

**Demo footage** in the GIFs and screenshot, trimmed and captioned: [*Tears of Steel*](https://mango.blender.org), (CC) Blender Foundation | mango.blender.org, under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). *Sintel* is © copyright Blender Foundation | [www.sintel.org](https://www.sintel.org), also CC BY 3.0. The *Elephants Dream* poster is from the Blender Foundation's [open movie](https://orange.blender.org), under [CC BY 2.5](https://creativecommons.org/licenses/by/2.5/).

**Acknowledgements:** edge snapping follows the ideas in *Oh Snap* (Fernquist, Shoemaker and Booth, INTERACT 2011). The iPhone scroll lock under sheets follows [React Aria](https://react-spectrum.adobe.com/react-aria/)'s `usePreventScroll` approach.

## License

Media Clips is free software under the [GNU Affero General Public License v3.0](LICENSE). If you run a modified version for other people over a network, you must offer them its source code.

Third-party components keep their own licences: see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

Media Clips is not affiliated with or endorsed by Plex or Tautulli.
