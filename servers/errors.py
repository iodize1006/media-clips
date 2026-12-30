"""Errors the media-server layer raises, for the whole app."""


class ClipError(Exception):
    """A problem worth showing the user as-is. status is the HTTP
    code the API answers with: 400 for bad input, 502 when Tautulli or
    Plex fails."""
    def __init__(self, msg, status=400, public=None):
        super().__init__(msg)
        self.status = status
        self.public = public        # what anyone but the admin sees, when set


class ServerError(ClipError):
    """The media server didn't answer ("unreachable") or refused ("failed").
    The message is the owner's; users only see `public`."""
    def __init__(self, msg, reason, status=502, public="Media server unavailable"):
        super().__init__(msg, status=status, public=public)
        self.reason = reason


class TautulliError(ServerError):
    """Tautulli missing, unreachable or misconfigured. The message says
    what's wrong and which .env line to check. reason: unset, unreachable,
    not_tautulli, bad_key, bad_user, failed."""
    def __init__(self, msg, reason, status=502):
        super().__init__(msg, reason, status=status, public="Play history unavailable")
