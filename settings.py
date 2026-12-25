"""settings.py - tunables edited from the admin page, stored in SQLite.

    import settings as S
    S.get("temp_clip_expiry_hours")   # current value (override or built-in default)
    S.update({"quality": 18})         # validate and save; None resets to default

One source of truth: every tunable has a built-in default below, and the
database holds only what was changed from /admin. What the app needs to
start (secrets, URLs, OWNER_PLEX_ID, paths, codecs) stays in .env.

On the first start with a database, any of these set in .env (each spec's
`env` name) are copied in once; afterwards /admin is the source of truth and
.env is ignored for them. If the database can't be opened (no /config
mount), values come from the environment, then the
defaults, and saving from /admin reports an error.
"""
import logging
import os
import sqlite3
import threading
import time

import naming as N

DB_PATH = os.environ.get("SETTINGS_DB", "/config/media-clips.db")
CONFIG_DIR = os.path.dirname(os.path.abspath(DB_PATH))

log = logging.getLogger("uvicorn.error")

# key: label, help, type, default, min, max, the env var copied in on the
# first start, and how the admin page shows it (ui: unit label, scale = stored
# units per UI unit, so the page shows value / scale).
# Fixed values, not settings on /admin: whether each was worth a setting was
# a toss-up, and a toss-up stays off the page.
ERROR_KEEP_DAYS = 90          # Problems on /admin
USAGE_KEEP_DAYS = 30          # Usage on /admin, while Keep usage is on
LOUDNESS_TARGET = -16.0       # LUFS for exports and Preview
LARGE_CLIP_BYTES = 100_000_000   # the Done screen's "too large" note
MANAGED_MAX_JOBS = 1          # exports one user may have queued or encoding at a time
CLIP_SECONDS = 10             # a new selection with no line or frame to size it (GIF: 2 s, in the page)

SPECS = {
    "temp_clip_expiry_hours": dict(
        label="Temporary clip expiry", type=float, default=24.0, min=0.05, max=168.0,
        env="TEMP_CLIP_EXPIRY_HOURS", unit="hours", scale=1, step=0.25, presets=[1, 6, 12, 24, 48, 72, 168],
        help="How long exports stay in storage and Recent clips before deletion. "
             "Clips saved to vault are not deleted, their Recent clips entry disappears after this time."),
    "quality": dict(
        label="Encode quality", type=int, default=20, min=1, max=51,
        env="ENCODE_QUALITY", unit="ICQ", scale=1, step=1, presets=[16, 18, 20, 22, 24, 26], no_custom=True,
        help="Lower is better and bigger. 20 is about 7 Mbps at 1080p. The CPU encoder reads it as CRF. "
             "GPU encoders get an offset for about the same picture."),
    "hardware_acceleration": dict(
        label="Hardware acceleration", type=int, default=1, min=0, max=1, toggle=True,
        env="HARDWARE_ACCELERATION", unit="", scale=1, step=1, choices=[0, 1], names={0: "Off", 1: "On"},
        help="On: GPU decodes and encodes. CPU works as fallback. "
             "Off: CPU handles both. Significantly slower."),
    # encoders.py. Shown under Hardware acceleration while
    # it's on. Values are stored: never renumber (encoders.AUTO/QSV/CPU/VAAPI/NVENC).
    "encoder": dict(
        label="Encoder", type=int, default=0, min=0, max=4, no_custom=True,
        env="ENCODER", unit="", scale=1, step=1, choices=[0, 1, 4, 3, 2],
        names={0: "Auto", 1: "Intel Quick Sync", 4: "NVIDIA", 3: "VA-API", 2: "CPU"},
        help="Auto: tests the GPU and picks its encoder. CPU still works as fallback. "
             "CPU: significantly slower, but needs no GPU or passthrough."),
    # Problems and Usage on /admin (telemetry.py). Kept on this server only.
    "usage_days": dict(
        label="Keep usage", type=int, default=0, min=0, max=365, group="diagnostics", toggle=True,
        env="USAGE_DAYS", unit="", scale=1, step=1, choices=[0, USAGE_KEEP_DAYS], names={0: "Off", USAGE_KEEP_DAYS: "On"},
        help="Screens opened, time on each, taps and searches (not what was typed), "
             f"kept {USAGE_KEEP_DAYS} days. People see a note in their account menu while on."),
    # Default limits for users; per-user overrides in /admin's User
    # management. The owner only with Apply to owner.
    # group="users": /admin → User management → Default limits.
    # 0 = Unlimited for length and clips held, Never ask for the confirm;
    # presets are the picker's rows, any whole value in range is a Custom… one.
    "default_max_height": dict(
        label="Max resolution", type=int, default=720, min=480, max=2160, group="users", no_custom=True,
        env="DEFAULT_MAX_HEIGHT", unit="p", scale=1, step=1, choices=[480, 720, 1080, 2160],
        help="The highest output a user can pick."),
    "default_max_clip_seconds": dict(
        label="Max clip length", type=int, default=180, min=0, max=7200, group="users",
        env="DEFAULT_MAX_CLIP_SECONDS", unit="minutes", scale=60, step=0.5,
        presets=[30, 60, 90, 120, 180, 300, 600], zero="Unlimited",
        help=""),
    "default_confirm_above_seconds": dict(
        label="Long-clip confirm", type=int, default=90, min=0, max=7200, group="users",
        env="DEFAULT_CONFIRM_ABOVE_SECONDS", unit="minutes", scale=60, step=0.5,
        presets=[30, 60, 90, 120, 180, 300], zero="Never ask",
        help="Clips past this length require user confirmation before export."),
    "default_max_temp_clips": dict(
        label="Temporary clips per user", type=int, default=10, min=0, max=100, group="users",
        env="DEFAULT_MAX_TEMP_CLIPS", unit="clips", scale=1, step=1, presets=[3, 5, 10, 20, 50], zero="Unlimited",
        help="Total exports allowed at a time, including exports in progress. "
             "Count drops as a user's recent clips expire."),
    # Apply to owner: the owner gets the default limits too (resolution,
    # length, confirm, the temporary-clip cap; never the job cap). Limits of
    # the owner's own (their row in User management) win.
    "apply_to_owner": dict(
        label="Apply to server owner", type=int, default=0, min=0, max=1, group="owner", toggle=True,
        env="APPLY_TO_OWNER", unit="", scale=1, step=1, choices=[0, 1], names={0: "Off", 1: "On"},
        help="On: server owner gets default limits. Off: no limits. Customizable under Signed in."),
}

_lock = threading.Lock()
_vals = None          # key -> value, everything resolved
_set_keys = set()       # keys with a saved or .env value (stored())
_db_ok = False
_db_err = None


class SettingsError(ValueError):
    pass


def _coerce(key, raw):
    spec = SPECS[key]
    if spec["type"] is str:
        try:
            return N.check_template(raw)
        except ValueError as e:
            raise SettingsError(f"{spec['label']}: {e}")
    try:
        v = spec["type"](float(raw)) if spec["type"] is int else spec["type"](raw)
    except (TypeError, ValueError):
        raise SettingsError(f"{spec['label']}: not a number")
    if spec["type"] is int and float(raw) != v:
        raise SettingsError(f"{spec['label']}: whole {('seconds' if spec['scale'] == 60 else spec['unit'])} only")
    if spec.get("choices") and v not in spec["choices"]:
        raise SettingsError(f"{spec['label']}: one of {', '.join(str(x) for x in spec['choices'])}")
    if not spec["min"] <= v <= spec["max"]:
        lo, hi = (x / spec["scale"] for x in (spec["min"], spec["max"]))
        raise SettingsError(f"{spec['label']}: {lo:g}–{hi:g} {spec['unit']}")
    return v


def _stored(v):
    """Database text for a value: numbers as repr (round-trips floats), text as is."""
    return v if isinstance(v, str) else repr(v)


def _connect():
    con = sqlite3.connect(DB_PATH, timeout=5)
    con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL)")
    con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    return con


def _env_value(key):
    name = SPECS[key]["env"]
    raw = os.environ.get(name)
    if raw in (None, ""):
        return None
    try:
        return _coerce(key, raw)
    except SettingsError as e:
        log.warning("settings: ignoring %s=%r (%s)", name, raw, e)
        return None


def _load():
    """Resolve every value once; the lock is held by the caller."""
    global _vals, _db_ok, _db_err, _set_keys
    vals = {k: s["default"] for k, s in SPECS.items()}
    set_keys = set()
    try:
        with _connect() as con:
            if not con.execute("SELECT 1 FROM meta WHERE key='env_imported'").fetchone():
                n = 0
                for k in SPECS:
                    v = _env_value(k)
                    if v is not None and v != SPECS[k]["default"]:
                        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?, ?)", (k, _stored(v), time.time()))
                        n += 1
                con.execute("INSERT INTO meta VALUES ('env_imported', ?)", (str(time.time()),))
                log.info("settings: first start, copied %d value(s) from media-clips.env into %s", n, DB_PATH)
            for k, raw in con.execute("SELECT key, value FROM settings"):
                if k in SPECS:
                    try:
                        vals[k] = _coerce(k, raw)
                        set_keys.add(k)
                    except SettingsError as e:
                        log.warning("settings: ignoring stored %s=%r (%s)", k, raw, e)
        _db_ok, _db_err = True, None
    except sqlite3.Error as e:
        # No database (CLI test container, or /config not mounted): the
        # environment, then the defaults. Saving will say why it can't.
        _db_ok, _db_err = False, f"{DB_PATH}: {e}"
        log.warning("settings: database unavailable (%s); using .env and defaults", _db_err)
        for k in SPECS:
            v = _env_value(k)
            if v is not None:
                vals[k] = v
                set_keys.add(k)
    _vals, _set_keys = vals, set_keys


def first_time(key):
    """True once per settings database: the first call for key records it.
    False when there's no database (nothing could be recorded)."""
    try:
        with _lock, _connect() as con:
            return con.execute("INSERT OR IGNORE INTO meta VALUES (?, ?)", (key, str(time.time()))).rowcount == 1
    except sqlite3.Error:
        return False


def meta_get(keys):
    """{key: value} for the meta keys that are set. Raises sqlite3.Error
    when there's no database."""
    with _lock, _connect() as con:
        q = "SELECT key, value FROM meta WHERE key IN (%s)" % ",".join("?" * len(keys))
        return dict(con.execute(q, list(keys)).fetchall())


def meta_set(key, value):
    """Record a meta key (kept if already set). Raises sqlite3.Error when
    there's no database."""
    with _lock, _connect() as con:
        con.execute("INSERT OR IGNORE INTO meta VALUES (?, ?)", (key, str(value)))


def stored(key):
    """The value was set (saved on /admin, or from .env), not just the default."""
    with _lock:
        if _vals is None:
            _load()
        return key in _set_keys


def get(key):
    with _lock:
        if _vals is None:
            _load()
        return _vals[key]


def describe():
    """Everything the admin page needs, in stored units."""
    with _lock:
        if _vals is None:
            _load()
        return {
            "settings": [{"key": k, "label": s["label"], "help": s["help"], "value": _vals[k],
                          "default": s["default"], "min": s["min"], "max": s["max"],
                          "unit": s["unit"], "scale": s["scale"], "step": s["step"],
                          "int": s["type"] is int, "text": s["type"] is str, "group": s.get("group", "server"),
                          "choices": s.get("choices"), "presets": s.get("presets"),
                          "zero": s.get("zero"), "custom": not s.get("no_custom") and not s.get("choices"),
                          "toggle": bool(s.get("toggle")),
                          "names": {str(v): n for v, n in s.get("names", {}).items()} or None}
                         for k, s in SPECS.items()],
            "storage": {"path": DB_PATH, "ok": _db_ok, "error": _db_err},
        }


def update(changes):
    """Validate everything first, then save in one transaction. A value of
    None (or the default) removes the override."""
    unknown = [k for k in changes if k not in SPECS]
    if unknown:
        raise SettingsError(f"unknown setting: {', '.join(unknown)}")
    clean = {k: (None if v is None else _coerce(k, v)) for k, v in changes.items()}
    with _lock:
        if _vals is None:
            _load()
        if not _db_ok:
            raise SettingsError(f"can't save: settings database unavailable ({_db_err})")
        try:
            with _connect() as con:
                for k, v in clean.items():
                    if v is None or v == SPECS[k]["default"]:
                        con.execute("DELETE FROM settings WHERE key=?", (k,))
                    else:
                        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?, ?)", (k, _stored(v), time.time()))
        except sqlite3.Error as e:
            raise SettingsError(f"can't save: {e}") from e
        for k, v in clean.items():
            _vals[k] = SPECS[k]["default"] if v is None else v
            if v is None or v == SPECS[k]["default"]:
                _set_keys.discard(k)
            else:
                _set_keys.add(k)
    log.info("settings changed: %s", ", ".join(f"{k}={get(k)}" for k in clean))


def writable():
    """For /api/health."""
    with _lock:
        if _vals is None:
            _load()
        if not _db_ok:
            raise RuntimeError(_db_err)
        return f"{DB_PATH} open"
