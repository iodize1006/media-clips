"""naming.py - Media Clips folder and filename naming.

clean_title, sanitize and title_folder are a Python port of a bash sed
pipeline kept outside this repo; the filename slug rule is in
docs/spec/output.md. Both versions must pass
tests/testdata/sanitize-tests.tsv (test_naming); change that file first if
a rule changes.
"""
import re

_TRADEMARKS = re.compile("[™®©℠]")   # ™ ® © ℠
_MULTI_SPACE = re.compile(r"\s{2,}")
_CONTROL = re.compile(r"[\x00-\x1f]")
_YEAR = re.compile(r"[0-9]{4}")
_ENDS_IN_YEAR = re.compile(r"\([0-9]{4}\)$")


def clean_title(title):
    """Strip ™ ® © ℠, collapse runs of whitespace, trim the ends."""
    s = _TRADEMARKS.sub("", title)
    s = _MULTI_SPACE.sub(" ", s)
    return s.strip()


def sanitize(s):
    """Filesystem-safe name (Linux, Samba, Windows). Same steps, same order
    as the bash sed pipeline."""
    s = _CONTROL.sub("", s)                    # tr -d '\000-\037'
    s = s.replace(": ", " - ")                 # Harbor: Low Tide -> Harbor - Low Tide
    s = re.sub(r"[/\\:]", "-", s)              # Harbor/Tide -> Harbor-Tide
    s = re.sub(r'[*?"<>|]', "", s)             # removed
    s = _MULTI_SPACE.sub(" ", s)
    s = re.sub(r"^[\s.]*", "", s)              # leading dots/spaces
    s = re.sub(r"[\s.]*$", "", s)              # trailing dots/spaces
    return s


TITLE_BYTES = 150           # a title's bytes in a folder or vault file name (names allow 255)


def fit_bytes(s, n):
    """s cut to at most n bytes of UTF-8, never inside a character, with
    no separator or dot left at the end."""
    b = s.encode()
    if len(b) <= n:
        return s
    return b[:n].decode("utf-8", errors="ignore").rstrip(" -_.,")


def title_folder(title, year=None):
    """'Title (Year)', cleaned and sanitized. year must be 4 digits to be
    used (int or str); None, '' or '-' means no suffix. A title that already
    ends in '(YYYY)' is left alone. A title over TITLE_BYTES is shortened
    (the year kept): a longer folder name can't be made."""
    t = clean_title(title)
    y = "" if year is None else str(year)
    if _YEAR.fullmatch(y) and not _ENDS_IN_YEAR.search(t):
        t = f"{t} ({y})"
    s = sanitize(t)
    m = _ENDS_IN_YEAR.search(s)
    year_part = s[m.start():] if m else ""
    head = s[:len(s) - len(year_part)].rstrip()
    if len(head.encode()) > TITLE_BYTES:
        s = sanitize(" ".join(x for x in (fit_bytes(head, TITLE_BYTES), year_part) if x))
    return s


def title_slug(title):
    """Short title for filenames, no year: clean_title + sanitize, then
    ' - ' -> '-', spaces -> '-', repeated '-' collapsed.
    Harbor: Low Tide -> Harbor-Low-Tide"""
    s = sanitize(clean_title(title))
    s = s.replace(" - ", "-")
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"-{2,}", "-", s)
    return fit_bytes(s, TITLE_BYTES)        # the vault name's date, episode and time fit beside it


# ---------- temporary clip filenames ----------
# The clip filename (fixed, not a setting). Title first by default; the
# save date lives in the file's creation_time (Immich shows it), so it's
# left out of the name unless asked for. Vault clips keep their date-first
# names (clipper.plan) so they sort in the folder.

NAME_BYTES = 200            # filename bytes before the extension (ext4 / ZFS allow 255)
FILENAME_TOKENS = ("title", "season", "episode", "episode_title", "start", "date", "time")
DEFAULT_TEMPLATE = "{title} - {episode} - {episode_title} - {start}"
_TOKEN = re.compile(r"\{([a-z_]+)\}")


def check_template(t):
    """The template, trimmed, or ValueError naming the problem."""
    if t is not None and not isinstance(t, str):
        raise ValueError("must be text")
    t = (t or "").strip()
    if not t:
        raise ValueError("can't be empty")
    if len(t) > 200:
        raise ValueError("200 characters at most")
    bad = [x for x in _TOKEN.findall(t) if x not in FILENAME_TOKENS]
    if bad:
        raise ValueError(f"unknown field {{{bad[0]}}}; fields: " + " ".join(f"{{{x}}}" for x in FILENAME_TOKENS))
    if not _TOKEN.search(t):
        raise ValueError("needs at least one field, such as {title}")
    if re.search(r"[{}]", _TOKEN.sub("", t)):
        raise ValueError("a { or } outside a field")
    return t


def clip_filename(template, *, title, year=None, season=None, episode=None, episode_title="",
                  start=0, saved=None, ext=".mp4"):
    """'Movie (2010) - 00.41.10.mp4', 'Show - S01E02 - Title - 00.41.10.mp4'.
    title: the movie or show; year is added for movies only (season is None).
    A field with no value (a movie's episode) drops out with the template
    text just before it (or after it, when it comes first), so separators
    inside the titles themselves ("Harbor, Harbor... Tide!") are never touched.
    Times use dots (Windows and Android file pickers reject colons)."""
    s = int(start)
    is_ep = season is not None
    vals = {
        "title": title_folder(title, None if is_ep else year),
        "season": f"S{int(season):02d}" if is_ep else "",
        "episode": (f"S{int(season):02d}E{int(episode):02d}" if is_ep and episode is not None else ""),
        "episode_title": sanitize(clean_title(episode_title or "")) if is_ep else "",
        "start": f"{s // 3600:02d}.{s % 3600 // 60:02d}.{s % 60:02d}",
        "date": saved.strftime("%Y-%m-%d") if saved else "",
        "time": saved.strftime("%H.%M.%S") if saved else "",
    }
    # Too long for the filesystem (Linux allows 255 bytes per name): shorten
    # the longer of the title and the episode title, a bit at a time, never
    # the times.
    def over():
        return len(_render(template, vals).encode()) - NAME_BYTES
    while over() > 0 and (vals["title"] or vals["episode_title"]):
        key = max(("episode_title", "title"), key=lambda k: len(vals[k]))
        v = vals[key]
        vals[key] = v[:max(0, len(v) - max(1, over() // 6))].rstrip(" -_.,")   # small steps keep both readable
    name = _render(template, vals)
    if len(name.encode()) > NAME_BYTES:          # a template full of literal text
        name = name.encode()[:NAME_BYTES].decode("utf-8", errors="ignore").rstrip(" -_.")
    return (name or "clip") + ext


def _render(template, vals):
    """Fill the template. A field with no value drops out with the template
    text just before it (after it, when no field before it has a value)."""
    bits = _TOKEN.split(template)          # [text, field, text, field, ..., text]
    texts, fields = bits[0::2], [vals.get(f, "") for f in bits[1::2]]
    for i, v in enumerate(fields):
        if v:
            continue
        if any(fields[:i]):
            texts[i] = ""
        else:
            texts[i + 1] = ""
    name = "".join(t + (fields[i] if i < len(fields) else "") for i, t in enumerate(texts))
    return sanitize(name.strip(" -_."))
