"""index_db.py - the dialogue index database (schema and migrations only).

    con = open_index()          # created or brought up to date, then open

One SQLite file, /config/dialogue-index.db (INDEX_DB), separate from the
settings database: it's big (about 0.12 GB per 1,000 movies and episodes
once compacted, plus about 0.08 GB of stored raw tracks in
/config/dialogue-raw; measured on an 18,500-item library) and
can be rebuilt from the media, while settings can't.

Versions live in PRAGMA user_version. An empty file gets BASELINE, the
whole schema as of 1.0 (version BASE). After that, MIGRATIONS[i] takes
the database from BASE + i to BASE + i + 1, in one transaction. A shipped
migration is never edited, only followed by a new one, so an upgrade
never needs a wipe. A database from a newer build is refused rather than
guessed at, and so is one from a build before 1.0 (the pre-release
migrations were folded into BASELINE).

Written by indexer.py (rules in ingest.py).
"""
import os
import sqlite3

DB_PATH = os.environ.get("INDEX_DB", "/config/dialogue-index.db")

BASE = 17   # the pre-release schema count, kept so 1.0's schema has the version it had

# The whole schema as of 1.0. Column order matters (some inserts are positional).
BASELINE = """
    CREATE TABLE media (
        id            INTEGER PRIMARY KEY,
        rating_key    TEXT NOT NULL,
        kind          TEXT NOT NULL CHECK (kind IN ('movie', 'episode')),
        section       TEXT,                 -- library section ID
        show_key      TEXT,                 -- episodes: the show's rating key
        season_key    TEXT,
        season_index  INTEGER,
        episode_index INTEGER,
        title         TEXT,
        path          TEXT NOT NULL,
        mtime_ns      INTEGER NOT NULL,
        stream_id     TEXT NOT NULL,        -- the media server's subtitle stream ID
        language      TEXT,                 -- ISO 639-2, B form (clipper.lang_norm)
        source        TEXT NOT NULL CHECK (source IN ('text', 'ocr', 'asr')),
        indexed_at    REAL NOT NULL,
        script        TEXT,                 -- original | translation | dub
        ingest_version INTEGER NOT NULL DEFAULT 0,
        script_name   TEXT,                 -- a script's own name ("Netflix dub"); NULL: none known
        audio_pos     INTEGER,              -- the audio track (0:a:N) a dub script goes with
        UNIQUE (path, mtime_ns, stream_id)
    );
    CREATE INDEX media_rating_key ON media (rating_key);
    CREATE INDEX media_show ON media (show_key, season_index, episode_index);

    CREATE TABLE lines (
        id       INTEGER PRIMARY KEY,
        media_id INTEGER NOT NULL REFERENCES media (id) ON DELETE CASCADE,
        start_ms INTEGER NOT NULL,
        end_ms   INTEGER NOT NULL,
        text     TEXT NOT NULL,             -- as shown
        plain    TEXT                       -- cleaned for search (search.plain)
    );
    CREATE INDEX lines_media ON lines (media_id, start_ms);

    -- Whole-word search over lines.plain, prefixes indexed so the word being
    -- typed still matches; kept in step with lines by triggers.
    CREATE VIRTUAL TABLE lines_fts USING fts5 (plain, content = 'lines', content_rowid = 'id',
        tokenize = 'unicode61 remove_diacritics 2', prefix = '2 3');
    CREATE TRIGGER lines_ai AFTER INSERT ON lines BEGIN
        INSERT INTO lines_fts (rowid, plain) VALUES (new.id, new.plain);
    END;
    CREATE TRIGGER lines_ad AFTER DELETE ON lines BEGIN
        INSERT INTO lines_fts (lines_fts, rowid, plain) VALUES ('delete', old.id, old.plain);
    END;
    CREATE TRIGGER lines_au AFTER UPDATE ON lines BEGIN
        INSERT INTO lines_fts (lines_fts, rowid, plain) VALUES ('delete', old.id, old.plain);
        INSERT INTO lines_fts (rowid, plain) VALUES (new.id, new.plain);
    END;

    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);

    -- One row per file and language read, so a stopped run resumes and gaps can be listed.
    CREATE TABLE files (
        path           TEXT NOT NULL,
        language       TEXT NOT NULL,         -- the wanted language it was read for
        mtime_ns       INTEGER NOT NULL,
        rating_key     TEXT,
        state          TEXT NOT NULL CHECK (state IN ('indexed', 'no_text', 'error')),
        ingest_version INTEGER NOT NULL,
        tracks         INTEGER NOT NULL DEFAULT 0,   -- tracks indexed
        lines          INTEGER NOT NULL DEFAULT 0,
        read_seconds   REAL,                  -- whole-file read; NULL when cleaned from stored raw tracks
        bytes          INTEGER,
        note           TEXT,                  -- why no text, or the error
        done_at        REAL NOT NULL,
        sidecars       TEXT,                  -- fingerprint of the subtitle files beside it
        ocr_seconds    REAL,                  -- its OCR time (worker.ocr_model); NULL: no OCR
        kind           TEXT,                  -- movie | episode | gone; NULL: not looked up yet
        show_key       TEXT,
        show_title     TEXT,
        title          TEXT,                  -- "S01E02 · Title", "Title (Year)"
        versions       TEXT,                  -- JSON, indexer.file_versions; NULL until cleaned
        PRIMARY KEY (path, language)
    );
    CREATE INDEX files_rating_key ON files (rating_key);
    CREATE INDEX files_state ON files (state);
    CREATE INDEX files_show ON files (show_key);

    -- Tracks /admin told the rules never to use, or marked as dialogue or
    -- commentary; each for the file as it was then (mtime_ns; NULL: any).
    CREATE TABLE track_skips (
        path       TEXT NOT NULL,
        stream_id  TEXT NOT NULL,
        reason     TEXT,
        created_at REAL NOT NULL,
        mtime_ns   INTEGER,
        PRIMARY KEY (path, stream_id)
    );
    CREATE TABLE track_roles (
        path       TEXT NOT NULL,
        stream_id  TEXT NOT NULL,
        role       TEXT NOT NULL CHECK (role IN ('dialogue', 'commentary')),
        created_at REAL NOT NULL,
        mtime_ns   INTEGER,
        PRIMARY KEY (path, stream_id)
    );

    -- Written before the worker reads a file, removed when the read ends: a
    -- row left after a restart means the process died mid-read (worker.MAX_TRIES).
    CREATE TABLE attempts (
        path       TEXT NOT NULL,
        language   TEXT NOT NULL,
        mtime_ns   INTEGER NOT NULL,
        tries      INTEGER NOT NULL,
        started_at REAL NOT NULL,
        PRIMARY KEY (path, language)
    );

    -- Report wrong dialogue.
    CREATE TABLE reports (
        id          INTEGER PRIMARY KEY,
        rating_key  TEXT NOT NULL,
        path        TEXT,
        stream_id   TEXT,                     -- the track the page listed
        language    TEXT,
        title       TEXT,                     -- what the item was called, for /admin
        reason      TEXT NOT NULL,            -- wrong_film | out_of_sync | wrong_language | garbled | other
        note        TEXT,
        account     TEXT,                     -- who reported it (auth.py account id)
        at_ms       INTEGER,                  -- where in the item they were
        created_at  REAL NOT NULL,
        state       TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'skipped', 'reread', 'dismissed', 'marked')),
        resolved_at REAL
    );
    CREATE INDEX reports_state ON reports (state, created_at);

    -- Listening (listen.py). layout: listen.layout_of, the file's audio and
    -- subtitle tracks. scope: the show's rating key, or the movie's.
    CREATE TABLE match_runs (
        scope    TEXT NOT NULL,
        layout   TEXT NOT NULL,
        verdict  TEXT NOT NULL,
        version  TEXT NOT NULL,               -- rules and model; a change listens again
        model    TEXT,
        path     TEXT,
        note     TEXT,
        run_at   REAL NOT NULL,
        PRIMARY KEY (scope, layout)
    );
    CREATE TABLE match_layouts (
        path      TEXT PRIMARY KEY,
        mtime_ns  INTEGER NOT NULL,
        scope     TEXT NOT NULL,
        layout    TEXT NOT NULL,
        audio_key TEXT NOT NULL DEFAULT ''    -- listen.audio_key
    );
    CREATE TABLE track_matches (
        scope      TEXT NOT NULL,
        layout     TEXT NOT NULL,
        sig        TEXT NOT NULL,             -- indexer.track_sig
        script     TEXT NOT NULL CHECK (script IN ('translation', 'dub')),
        audio_pos  INTEGER,
        audio_also TEXT,                      -- JSON: the same dub on more tracks
        score      REAL,
        model      TEXT,
        run_at     REAL NOT NULL,
        PRIMARY KEY (scope, layout, sig)
    );
    CREATE TABLE audio_matches (
        scope     TEXT NOT NULL,
        layout    TEXT NOT NULL,
        audio_pos INTEGER NOT NULL,
        verdict   TEXT NOT NULL CHECK (verdict IN ('pair', 'none', 'unreadable')),
        score     REAL,
        run_at    REAL NOT NULL,
        PRIMARY KEY (scope, layout, audio_pos)
    );
    -- Labels set by hand on the Clip screen; layout '' = any layout of the show.
    CREATE TABLE track_labels (
        scope      TEXT NOT NULL,
        layout     TEXT NOT NULL DEFAULT '',
        sig        TEXT NOT NULL,
        script     TEXT NOT NULL CHECK (script IN ('translation', 'dub', 'commentary', 'signs', 'empty')),
        name       TEXT,
        audio_pos  INTEGER,
        set_at     REAL NOT NULL,
        PRIMARY KEY (scope, layout, sig)
    );
"""

# MIGRATIONS[i]: BASE + i -> BASE + i + 1. SQL, or the name of a function
# here starting "_m" (taking the connection).
MIGRATIONS = []


def insert_lines(con, media_id, rows):
    """rows: [(start_ms, end_ms, text)]. Every writer goes through here, so
    the search copy (plain) is never missing."""
    import search as SR
    con.executemany("INSERT INTO lines (media_id, start_ms, end_ms, text, plain) VALUES (?,?,?,?,?)",
                    [(media_id, a, b, t, SR.plain(t)) for a, b, t in rows])

LATEST = BASE + len(MIGRATIONS)


class IndexDBError(RuntimeError):
    pass


def version(con):
    return con.execute("PRAGMA user_version").fetchone()[0]


def _run(con, script, to):
    """One step in one transaction, then the version."""
    try:
        con.execute("BEGIN")
        if script.startswith("_m"):          # a Python step (named, so the list stays plain data)
            globals()[script](con)
        else:
            # executescript would commit on its own; run the statements one by one.
            for stmt in _statements(script):
                con.execute(stmt)
        con.execute(f"PRAGMA user_version = {to}")
        con.execute("COMMIT")
    except Exception as e:      # a Python step can fail with more than sqlite3.Error
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise IndexDBError(f"dialogue index migration {to} failed: {e}") from e


def migrate(con):
    """Create the schema, or apply every migration the database hasn't had.
    Returns (from, to)."""
    start = version(con)
    if start > LATEST:
        raise IndexDBError(f"dialogue index is schema {start}, newer than this build ({LATEST}); "
                          "update the app or move the file aside")
    if 0 < start < BASE:
        raise IndexDBError(f"dialogue index is schema {start}, from a build before 1.0; "
                          "move the file aside to start a new index")
    if start == 0:
        _run(con, BASELINE, BASE)
    for v in range(max(start, BASE), LATEST):
        _run(con, MIGRATIONS[v - BASE], v + 1)
    return start, LATEST


def _statements(script):
    """Split a migration into statements, keeping trigger bodies whole."""
    out, buf = [], ""
    for line in script.splitlines():
        line = line.split("--", 1)[0] if "--" in line else line
        if not line.strip():
            continue
        buf += line + "\n"
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        raise IndexDBError(f"incomplete statement in migration: {buf.strip()[:80]}")
    return out


def open_index(path=None):
    """The index, created or migrated as needed. isolation_level=None:
    transactions are explicit (migrate, and later the indexer)."""
    path = path or DB_PATH
    con = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
    if con.execute("PRAGMA page_count").fetchone()[0] == 0:
        # A new index frees pages in steps (incremental_vacuum), never by a
        # full rewrite; it must be set before the first table.
        con.execute("PRAGMA auto_vacuum = INCREMENTAL")
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA foreign_keys = ON")
    migrate(con)
    return con


def describe(path=None):
    """For /api/health: schema version and how much is indexed."""
    con = open_index(path)
    try:
        items = con.execute("SELECT count(*) FROM media").fetchone()[0]
        lines = con.execute("SELECT count(*) FROM lines").fetchone()[0]
        return f"{path or DB_PATH} schema {version(con)}, {items} items, {lines} lines"
    finally:
        con.close()


# ---- Compaction -------------------------------------------------------------
# A re-clean rewrites every line whose text changed, and the whole track when
# its line times did. FTS5 keeps every delete as a tombstone until its
# segments merge, and SQLite never gives empty pages back by itself. One
# index after many re-cleans: 6.3 GB, of which the search index was 4.8 GB;
# merged and compacted 2.2 GB, with identical search results
# (tools/index_compact_measure.py on a copy). Both are done here in short
# steps, each its own transaction, so searches and other writers never wait
# long (on that index one 'optimize' held the write lock 150 s and put
# 4.8 GB through the WAL).

CHURN_KEY = "fts_churn"          # lines written since the search index was last fully merged
MERGE_PAGES = 200                # pages of FTS merge work per step (~0.2 s)
VACUUM_PAGES = 2000              # free pages given back per step (8 MB at 4 KB pages)
CHURN_MIN = 200_000              # lines written before a merge is worth it...
CHURN_SHARE = 0.25               # ...or this share of the index, whichever is more
FREE_MIN_SHARE, FREE_MIN_BYTES = 0.10, 256 * 2 ** 20   # free pages worth giving back


def note_churn(con, n):
    """Count n lines written (inside the writer's transaction)."""
    if n:
        con.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE"
                    " SET value = CAST(value AS INTEGER) + excluded.value", (CHURN_KEY, int(n)))


def compaction_due(con):
    """(merge, give_back): the search index has had a quarter of its lines
    (200k at least) rewritten since its last full merge, or was never merged;
    and free pages are 10% of the file or 256 MB."""
    row = con.execute("SELECT value FROM meta WHERE key = ?", (CHURN_KEY,)).fetchone()
    lines = con.execute("SELECT COALESCE(MAX(id), 0) FROM lines").fetchone()[0]
    churn = int(row[0]) if row else None
    merge = lines > 0 and (churn is None or churn >= max(CHURN_MIN, CHURN_SHARE * lines))
    ps, pc, fl = (con.execute(f"PRAGMA {p}").fetchone()[0] for p in ("page_size", "page_count", "freelist_count"))
    give = fl > 0 and (fl >= FREE_MIN_SHARE * pc or fl * ps >= FREE_MIN_BYTES)
    return merge, give


def merge_step(con):
    """One step of merging the search index toward one segment (the same
    result as 'optimize'). True while there's more to do. A step that
    stopped half way picks up where it was on the next call."""
    before = con.total_changes
    con.execute("INSERT INTO lines_fts (lines_fts, rank) VALUES ('merge', ?)", (-MERGE_PAGES,))
    if con.total_changes - before < 2:
        con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, 0)", (CHURN_KEY,))
        return False
    return True


def incremental(con):
    return con.execute("PRAGMA auto_vacuum").fetchone()[0] == 2


def give_back_step(con):
    """Free pages back to the disk, VACUUM_PAGES at a time (incremental
    index). Pages left to free."""
    # It frees one page per row stepped: fetchall, or execute() frees one.
    con.execute(f"PRAGMA incremental_vacuum({VACUUM_PAGES})").fetchall()
    return con.execute("PRAGMA freelist_count").fetchone()[0]


def vacuum_bytes(con):
    """Free space a full VACUUM needs beside the index: its temp copy and
    the WAL, each about the compacted size, plus a margin."""
    ps, pc, fl = (con.execute(f"PRAGMA {p}").fetchone()[0] for p in ("page_size", "page_count", "freelist_count"))
    return 2 * (pc - fl) * ps + 512 * 2 ** 20


def to_incremental(con):
    """An index made without incremental auto_vacuum: one full VACUUM, which
    also switches it to giving pages back in steps from then on. Writers
    wait for it (32 s measured on a large index); searches don't. Its temp
    copy goes where SQLITE_TMPDIR points (the image sets /config/.tmp,
    beside the index)."""
    con.execute("PRAGMA auto_vacuum = INCREMENTAL")
    con.execute("VACUUM")
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")

