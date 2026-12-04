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
