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
