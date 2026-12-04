"""Builds the passage index: overlapping windows of consecutive cues.

A window of WINDOW cues advanced by STRIDE means every pair of neighbouring cues shares a window,
so a phrase split across a cue boundary is still one match.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

WINDOW = 6
STRIDE = 3


def windows(n: int) -> list[tuple[int, int]]:
    if n <= 0:
        return []
    if n <= WINDOW:
        return [(0, n - 1)]
    spans = [(start, min(start + WINDOW, n) - 1) for start in range(0, n - WINDOW + STRIDE, STRIDE)]
    if spans[-1][1] < n - 1:
        spans.append((n - WINDOW, n - 1))
    return spans


def index_version(conn: sqlite3.Connection, version_id: int, texts: Sequence[str]) -> None:
    conn.executemany(
        "INSERT INTO passage (version_id, first_idx, last_idx, text) VALUES (?, ?, ?, ?)",
        [
            (version_id, first, last, " ".join(" ".join(t.split()) for t in texts[first : last + 1]))
            for first, last in windows(len(texts))
        ],
    )


def backfill_index(conn: sqlite3.Connection) -> int:
    """Index versions saved before search existed (or whose passages were lost). Returns the count."""
    missing = [
        r[0]
        for r in conn.execute(
            "SELECT id FROM track_version tv WHERE NOT EXISTS (SELECT 1 FROM passage p WHERE p.version_id = tv.id)"
        )
    ]
    for version_id in missing:
        texts = [r[0] for r in conn.execute("SELECT text FROM cue WHERE version_id = ? ORDER BY idx", (version_id,))]
        conn.execute("BEGIN IMMEDIATE")
        try:
            index_version(conn, version_id, texts)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    return len(missing)
