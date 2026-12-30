"""Errors the media-server layer raises, for the whole app."""


class ClipError(Exception):
    """A problem worth showing the user as-is. status is the HTTP
    code the API answers with: 400 for bad input, 502 when Tautulli or
    Plex fails."""
    def __init__(self, msg, status=400, public=None):
        super().__init__(msg)
        self.status = status
        self.public = public        # what anyone but the admin sees, when set


class TautulliError(ClipError):
    """Tautulli missing, unreachable or misconfigured (the app can't run
    without it). The message says what's wrong and
    which .env line to check; users only see `public`. reason: unset,
    unreachable, not_tautulli, bad_key, bad_user, failed."""
    def __init__(self, msg, reason, status=502):
        super().__init__(msg, status=status, public="Play history unavailable")
        self.reason = reason
