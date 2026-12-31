# Environment variables

Every variable Media Clips reads from `media-clips.env` (the compose file's `env_file:`). Only the required ones and Tautulli's are in the template; add any other line yourself. Recreate the container after a change: `docker compose up -d media-clips`.

## Required

| Variable | What it is |
|---|---|
| `PLEX_URL` | Plex's address as the container reaches it: the container name and Plex's own port on a shared Docker network (`http://plex:32400`, not a port mapped on the host), otherwise the server's IP (`http://192.168.1.10:32400`) |
| `PLEX_TOKEN` | A [Plex token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/) for the server owner's account |
| `OWNER_PLEX_ID` | The server owner's Plex account ID. Start once with it empty and the container's log names the number (`docker logs media-clips`), or open yourself in Tautulli → Users: it's the number after `user_id=` in the address. This account gets `/admin`, Keep in vault and no limits |

## Optional

| Variable | Default | What it does |
|---|---|---|
| `TAUTULLI_URL` | | Tautulli's address, the same way as Plex's (`http://tautulli:8181`: its own port, 8181). Set both of Tautulli's lines or neither (a key alone uses that address). Adds every play to History, with the tracks it used |
| `TAUTULLI_API_KEY` | | Tautulli → Settings → Web Interface → API key |
| `OUTPUT_CODEC` | `h264` | Kept clips: `h264` or `hevc` |
| `SHARE_CODEC` | `h264` | Temporary clips: `h264` plays everywhere |
| `INDEX_LANG` | `eng` | The dialogue index's language |
| `INDEX_OCR` | `1` | `0`: Image subtitles (OCR) starts off. Only before the `/admin` switch is first used |
| `INDEX_OCR_THREADS` | a quarter of the CPU threads, 1 to 4 | OCR processes at once |
| `MEDIA_SERVER_NAME` | `Plex` | The media server's name in the app's text |
| `PUBLIC_URL` | | This app's address (`https://clips.example.com`), removed from diagnostics files |
| `LOG_FILE` | `1` | `0`: no log file in `/config/logs`, the container log only |
| `PORT` | `2547` | The port inside the container. A clash on the host is fixed in compose's `ports:` line instead |
| `APP_VARIANT` | | For a second copy of the app beside your main one: `dev` or `demo` gives it its own name and home screen icon. Install it on a phone after setting this; an app installed earlier keeps the old name and icon until its browser updates it |
| `MEDIA_ROOTS` | | Replaces the list of allowed media folders, which is read from Plex's movie and show libraries. Colon-separated paths inside the container (`/data/movies:/data/tv`). Not needed for more than one library: mount each folder in compose |

## `/admin` settings at the first start

Read once, on the first start with an empty `/config`. After that `/admin` is where they change, and these lines are ignored.

| Variable | Default | Values |
|---|---|---|
| `TEMP_CLIP_EXPIRY_HOURS` | `24` | Hours a temporary clip is kept |
| `ENCODE_QUALITY` | `20` | Lower is better quality and bigger files |
| `HARDWARE_ACCELERATION` | `1` | `0`: CPU only |
| `ENCODER` | `0` | `0` Auto, `1` Intel Quick Sync, `2` CPU, `3` VA-API, `4` NVIDIA |
| `USAGE_DAYS` | `0` | `0` (off) or `30` |
| `DEFAULT_MAX_HEIGHT` | `720` | Users' limit: `480`, `720`, `1080` or `2160` |
| `DEFAULT_MAX_CLIP_SECONDS` | `180` | `0`: unlimited |
| `DEFAULT_CONFIRM_ABOVE_SECONDS` | `90` | `0`: never ask |
| `DEFAULT_MAX_TEMP_CLIPS` | `10` | `0`: unlimited |
| `APPLY_TO_OWNER` | `0` | `1`: the default limits apply to the server owner too |

## Paths and tuning

Leave these unless you need them.

| Variable | Default | What it is |
|---|---|---|
| `SETTINGS_DB` | `/config/media-clips.db` | Settings, sign-ins, users |
| `INDEX_DB` | `/config/dialogue-index.db` | The dialogue index |
| `DIALOGUE_RAW_DIR` | `/config/dialogue-raw` | Stored subtitle tracks |
| `WHISPER_MODELS` | `/config/whisper-models` | Match subtitles to audio's model |
| `WHISPER_THREADS` | half the CPU threads, 1 to 6 | Threads for Match subtitles to audio |
| `TESSERACT` | `tesseract` | The OCR program |
| `GIF_FONT_DIR` | the image's own | GIF caption fonts |
| `RENDER_NODE` | `/dev/dri/renderD128` | The GPU device for Intel and AMD |
| `PREVIEW_ENCODER` | the export encoder's H.264 | Forces one preview encoder (test setups) |
