"""SQLite storage: schema migrations and connection setup."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

MIGRATIONS: list[str] = [
    # 1: videos, immutable transcript versions and their ordered cues
    """
    CREATE TABLE video (
        video_id            TEXT PRIMARY KEY,
        title               TEXT,
        channel_name        TEXT,
        channel_url         TEXT,
        metadata_fetched_at TEXT,
        created_at          TEXT NOT NULL
    );
    CREATE TABLE track_version (
        id            INTEGER PRIMARY KEY,
        video_id      TEXT NOT NULL REFERENCES video(video_id) ON DELETE CASCADE,
        language_code TEXT NOT NULL,
        language_name TEXT,
        origin        TEXT NOT NULL CHECK (origin IN ('creator', 'auto', 'file', 'unknown')),
        source        TEXT NOT NULL,
        digest        TEXT NOT NULL,
        cue_count     INTEGER NOT NULL,
        is_current    INTEGER NOT NULL DEFAULT 1,
        fetched_at    TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        UNIQUE (video_id, language_code, origin, digest)
    );
    CREATE INDEX track_version_lookup ON track_version (video_id, language_code, origin, is_current);
    CREATE TABLE cue (
        version_id INTEGER NOT NULL REFERENCES track_version(id) ON DELETE CASCADE,
        idx        INTEGER NOT NULL,
        start_ms   INTEGER,
        end_ms     INTEGER,
        text       TEXT NOT NULL,
        PRIMARY KEY (version_id, idx)
    ) WITHOUT ROWID;
    """,
    # 2: channels, channel membership, durable import jobs
    """
    CREATE TABLE channel (
        channel_id            TEXT PRIMARY KEY,
        title                 TEXT,
        handle                TEXT,
        url                   TEXT NOT NULL,
        upload_count_estimate INTEGER,
        created_at            TEXT NOT NULL,
        updated_at            TEXT NOT NULL
    );
    CREATE INDEX channel_handle ON channel (lower(handle));
    ALTER TABLE video ADD COLUMN channel_id TEXT;
    CREATE INDEX video_channel ON video (channel_id);
    CREATE TABLE channel_video (
        channel_id    TEXT NOT NULL REFERENCES channel(channel_id) ON DELETE CASCADE,
        video_id      TEXT NOT NULL,
        position      INTEGER NOT NULL,
        title         TEXT,
        duration_s    INTEGER,
        first_seen_at TEXT NOT NULL,
        last_seen_at  TEXT NOT NULL,
        removed_at    TEXT,
        PRIMARY KEY (channel_id, video_id)
    );
    CREATE TABLE job (
        id                 INTEGER PRIMARY KEY,
        kind               TEXT NOT NULL CHECK (kind IN ('import', 'refresh')),
        channel_id         TEXT NOT NULL REFERENCES channel(channel_id) ON DELETE CASCADE,
        params             TEXT NOT NULL,
        request_key        TEXT,
        status             TEXT NOT NULL CHECK (status IN ('queued', 'discovering', 'fetching', 'completed',
                               'completed_with_issues', 'failed', 'cancelled')),
        discovery_complete INTEGER NOT NULL DEFAULT 0,
        discovery_started_at TEXT,
        consecutive_blocks INTEGER NOT NULL DEFAULT 0,
        error_code         TEXT,
        error_message      TEXT,
        next_run_at        TEXT,
        lease_until        TEXT,
        lease_owner        TEXT,
        created_at         TEXT NOT NULL,
        updated_at         TEXT NOT NULL,
        finished_at        TEXT
    );
    CREATE UNIQUE INDEX job_request_key ON job (request_key) WHERE request_key IS NOT NULL;
    CREATE INDEX job_runnable ON job (status, next_run_at);
    CREATE TABLE job_item (
        job_id          INTEGER NOT NULL REFERENCES job(id) ON DELETE CASCADE,
        video_id        TEXT NOT NULL,
        position        INTEGER NOT NULL,
        title           TEXT,
        status          TEXT NOT NULL CHECK (status IN ('pending', 'ready', 'absent', 'unavailable', 'retry',
                            'failed')),
        reused          INTEGER NOT NULL DEFAULT 0,
        version_id      INTEGER REFERENCES track_version(id) ON DELETE SET NULL,
        attempts        INTEGER NOT NULL DEFAULT 0,
        next_attempt_at TEXT,
        error_code      TEXT,
        error_message   TEXT,
        updated_at      TEXT NOT NULL,
        PRIMARY KEY (job_id, video_id)
    );
    CREATE INDEX job_item_queue ON job_item (job_id, status, position);
    """,
    # 3: full-text search over overlapping windows of cues (phrases may span cue boundaries)
    """
    CREATE TABLE passage (
        id         INTEGER PRIMARY KEY,
        version_id INTEGER NOT NULL REFERENCES track_version(id) ON DELETE CASCADE,
        first_idx  INTEGER NOT NULL,
        last_idx   INTEGER NOT NULL,
        text       TEXT NOT NULL
    );
    CREATE INDEX passage_version ON passage (version_id, first_idx);
    CREATE VIRTUAL TABLE passage_fts USING fts5(
        text, content='passage', content_rowid='id', tokenize='porter unicode61 remove_diacritics 2'
    );
    CREATE TRIGGER passage_ai AFTER INSERT ON passage BEGIN
        INSERT INTO passage_fts (rowid, text) VALUES (new.id, new.text);
    END;
    CREATE TRIGGER passage_ad AFTER DELETE ON passage BEGIN
        INSERT INTO passage_fts (passage_fts, rowid, text) VALUES ('delete', old.id, old.text);
    END;
    """,
]


def migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, script in enumerate(MIGRATIONS[current:], start=current + 1):
        conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA secure_delete = ON")  # deleted transcripts are overwritten, not just unlinked
    migrate(conn)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
