"""Where the media server and Tautulli are, from media-clips.env. Read as
CFG.PLEX_URL and so on at each call, so a test can point them elsewhere."""
import os

PLEX_URL = os.environ.get("PLEX_URL", "").rstrip("/")
PLEX_TOKEN = os.environ.get("PLEX_TOKEN", "")
# Tautulli is optional: neither set, it's off. A key alone uses its usual address.
TAUTULLI_API_KEY = os.environ.get("TAUTULLI_API_KEY", "")
TAUTULLI_URL = os.environ.get("TAUTULLI_URL", "").rstrip("/") or ("http://tautulli:8181" if TAUTULLI_API_KEY else "")
