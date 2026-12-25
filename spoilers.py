"""spoilers.py - one place that decides what an account may see.

Every endpoint that sends episode titles, thumbnails or (with the dialogue
index) dialogue lines passes them through here before they leave the
server. Blurring in the page isn't enough: the text and the image URL would
still be in the response.

    w = from_plex(meta)                       # Watch: watched, offset, duration
    prefs = Prefs.from_query("thumbs,titles") # what to hide, and the rule (Counts as watched)
    row = redact_episode(row, w, prefs)       # title masked, thumb flagged
    until = seen_until(w, prefs.rule)         # lines ending later are masked

Rules (Counts as watched: how far into an item an account may see):
  finished  only finished items
  stop      finished items, and an unfinished one up to its furthest
            recorded stop (default)
  furthest  everything up to the furthest episode reached in the show,
            for people who skip episodes

When unsure, hide: an item marked watched without a play, or a show whose
furthest episode isn't known, counts as unwatched.

An episode's title and thumbnail are hidden while it isn't started
(nothing watched, no stop), whatever the rule: the title card of a started
episode has been seen.
"""
import math
from dataclasses import dataclass, field

RULES = ("finished", "stop", "furthest")
DEFAULT_RULE = "stop"
TOGGLES = ("dialogue", "thumbs", "titles")
MASK = "Hidden episode title"   # sent instead of a hidden title; the page blurs it


@dataclass(frozen=True)
class Watch:
    """One account's watch state for one item. offset: the furthest
    recorded stop, in seconds (0 = none)."""
    watched: bool = False
    offset: int = 0
    duration: int = 0
    seen: str = None        # a Seen mark covers it (seen.py: item, season, show, through); counts as watched

    @property
    def started(self):
        return self.watched or self.offset > 0


@dataclass(frozen=True)
class Prefs:
    rule: str = DEFAULT_RULE
    hide: frozenset = field(default_factory=lambda: frozenset(TOGGLES))

    @classmethod
    def from_query(cls, hide=None, rule=None):
        """hide: comma list from the page ("thumbs,titles"; "" = nothing).
        None (an older page that doesn't send it) hides everything."""
        h = frozenset(TOGGLES) if hide is None else frozenset(
            x for x in (p.strip() for p in hide.split(",")) if x in TOGGLES)
        return cls(rule=rule if rule in RULES else DEFAULT_RULE, hide=h)


def from_plex(m):
    """Watch state from a Plex metadata dict, read with the account's own
    token (viewCount, viewOffset in ms, duration in ms)."""
    return Watch(watched=int(m.get("viewCount") or 0) > 0,
                 offset=int(m.get("viewOffset") or 0) // 1000,
                 duration=int(m.get("duration") or 0) // 1000)


def seen_until(w, rule=DEFAULT_RULE, reached=False):
    """How far into the item the account may see, in seconds: inf for all
    of it, 0 for none. reached: a later episode of the show has been
    started (only the "furthest" rule uses it)."""
    if w.watched:
        return math.inf
    if rule == "finished":
        return 0
    if rule == "furthest" and reached:
        return math.inf
    return max(0, w.offset)


def episode_hidden(w, rule=DEFAULT_RULE, reached=False):
    """Title and thumbnail hidden: not started, and (furthest rule) not
    passed either."""
    return not w.started and not (rule == "furthest" and reached)


def furthest_reached(episodes):
    """(season, index) of the furthest started episode in a show, or None.
    episodes: iterable of (season, index, Watch)."""
    started = [(s, i) for s, i, w in episodes if w.started]
    return max(started) if started else None


def is_reached(season, index, furthest):
    """Before the furthest episode started. Specials (season 0) are outside
    the order: a regular season's progress never reaches them, only a
    special started at or after this one (otherwise every special's title
    and picture would show once any episode was started)."""
    if furthest is None:
        return False
    if season == 0 and furthest[0] != 0:
        return False
    return (season, index) < furthest


def mask_label(label):
    """'S06E012 · Title' -> 'S06E012 · Hidden episode title'. The code stays."""
    code, sep, _ = label.partition(" · ")
    return f"{code} · {MASK}" if sep else label


def redact_episode(row, w, prefs, reached=False, label_key="label"):
    """A copy of an episode row with hidden=True/False and, when hidden,
    the title masked (titles toggle) and thumb_blur set (thumbs toggle;
    the caller turns that into a blurred image URL)."""
    out = dict(row)
    hidden = episode_hidden(w, prefs.rule, reached)
    out["hidden"] = hidden and bool(prefs.hide & {"titles", "thumbs"})
    if hidden and "titles" in prefs.hide and label_key in out:
        out[label_key] = mask_label(out[label_key])
    out["thumb_blur"] = hidden and "thumbs" in prefs.hide
    return out
