"""Messaging size limits and Make smaller (docs/spec/done-screen.md).

The limits are set by other services and can change, so they live here as
one table. The Done screen's size notes and Make smaller's choices both read
it (sent in the job view).

Make smaller re-exports a temporary clip to fit under one of the limits: a
video bitrate worked out from the target size and the clip's length (aiming
MARGIN under it), at the largest resolution that bitrate carries well, never
above the clip's own. A target the clip is too long to fit at watchable
quality is offered greyed (fits: False).
"""

# (bytes, name). Smallest first.
LIMITS = [
    (3_500_000, "MMS"),
    (20_000_000, "Discord"),
    (100_000_000, "RCS"),
]

# Make smaller is offered from this size up (the amber tier).
OFFER_FROM = 20_000_000

MARGIN = 0.95           # aim 5% under the limit
MUX_OVERHEAD = 0.98     # MP4 container and index
# Video kbps a resolution needs to look fine (H.264, typical film/TV), largest first.
FLOORS = [(1080, 2500), (720, 1200), (480, 350)]


def audio_kbps(total_kbps):
    return 128 if total_kbps >= 1000 else 96


def budget(target_bytes, seconds):
    """(video kbps, audio kbps) to land MARGIN under target_bytes."""
    seconds = max(seconds, 0.1)
    total = target_bytes * MARGIN * MUX_OVERHEAD * 8 / 1000 / seconds
    a = audio_kbps(total)
    return int(total - a), a


def pick_height(video_kbps, max_height):
    """The largest height the bitrate carries, never above max_height. None: too little."""
    for h, floor in FLOORS:
        if h <= max_height and video_kbps >= floor:
            return h
    return None


def options(size, seconds, max_height):
    """Make smaller's choices for a clip of `size` bytes, or [] when it isn't
    offered. Each: target (bytes), name, height, est (bytes), fits."""
    if not size or size <= OFFER_FROM:
        return []
    out = []
    for target, name in LIMITS:
        if target >= size:
            continue
        v, a = budget(target, seconds)
        h = pick_height(v, max_height)
        out.append({"target": target, "name": name, "height": h,
                    "est": int(target * MARGIN) if h else None, "fits": h is not None})
    # Biggest first: the gentlest change at the top.
    return sorted(out, key=lambda o: -o["target"])
