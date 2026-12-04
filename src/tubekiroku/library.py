"""The service layer: caching, versioning and paging of transcripts. Transport-agnostic."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from tubekiroku import db
from tubekiroku.errors import TubeKirokuError
from tubekiroku.models import (
    LanguageList,
    LanguageTrack,
    SavedTrack,
    Segment,
    SegmentWindow,
    TranscriptPage,
    VideoInfo,
)
from tubekiroku.search_index import backfill_index, index_version
from tubekiroku.sources.base import FetchedTrack, Origin, TranscriptSource, VideoMetadata
from tubekiroku.urls import parse_video_id, watch_url

Format = Literal["segments", "text"]
PARAGRAPH_MS = 30_000
SEGMENT_WINDOW_LIMIT = 400


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _digest(cues) -> str:
    h = hashlib.sha256()
    for c in cues:
        h.update(f"{c.start_ms}|{c.end_ms}|{c.text}\x1e".encode())
    return h.hexdigest()


def version_label(version_id: int) -> str:
    return f"tr_{version_id}"


def parse_version_label(label: str) -> int:
    if label.startswith("tr_") and label[3:].isdigit():
        return int(label[3:])
    raise TubeKirokuError("invalid_input", f"Not a transcript version ID: {label!r}")


DEFAULT_PAGE_SEGMENTS = 300


def encode_cursor(version_id: int, offset: int, fmt: Format, page_size: int) -> str:
    raw = json.dumps({"v": version_id, "o": offset, "f": fmt, "n": page_size}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[int, int, Format, int]:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        fmt = data["f"]
        if fmt not in ("segments", "text"):
            raise ValueError(fmt)
        return int(data["v"]), int(data["o"]), fmt, int(data.get("n", DEFAULT_PAGE_SEGMENTS))
    except (binascii.Error, ValueError, KeyError, TypeError) as exc:
        raise TubeKirokuError("cursor_invalid", "Cursor is malformed. Restart without a cursor.") from exc


def fmt_timestamp(ms: int | None) -> str:
    if ms is None:
        return "--:--"
    s = ms // 1000
    h, m, s = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def paragraphs(segments: list[Segment]) -> list[tuple[int | None, str]]:
    """Group cues into paragraphs of roughly PARAGRAPH_MS each (10 cues each when untimed)."""
    result: list[tuple[int | None, str]] = []
    current: list[str] = []
    para_start: int | None = None
    for seg in segments:
        starts_new = (
            seg.start_ms is not None and para_start is not None and seg.start_ms - para_start >= PARAGRAPH_MS
        ) or (seg.start_ms is None and len(current) >= 10)
        if starts_new and current:
            result.append((para_start, " ".join(current)))
            current = []
        if not current:
            para_start = seg.start_ms
        current.append(" ".join(seg.text.split()))
    if current:
        result.append((para_start, " ".join(current)))
    return result


def render_text(segments: list[Segment]) -> str:
    """Timestamped paragraphs: '[mm:ss] text'. Untimed paragraphs carry no prefix."""
    return "\n\n".join(
        f"[{fmt_timestamp(start)}] {text}" if start is not None else text for start, text in paragraphs(segments)
    )


ORIGIN_RANK_SQL = "CASE origin WHEN 'creator' THEN 0 WHEN 'file' THEN 1 ELSE 2 END"


def best_current_version(conn: sqlite3.Connection, video_id: str, language: str | None = None) -> sqlite3.Row | None:
    """The version a reader should see: current, in the language if given, creator > file > auto."""
    sql = "SELECT * FROM track_version WHERE video_id = ? AND is_current = 1"
    params: list = [video_id]
    if language:
        sql += " AND (lower(language_code) = lower(?) OR lower(language_code) LIKE lower(?) || '-%')"
        params += [language, language]
    return conn.execute(sql + f" ORDER BY {ORIGIN_RANK_SQL}, fetched_at DESC LIMIT 1", params).fetchone()


class Library:
    def __init__(self, db_path: Path, source: TranscriptSource) -> None:
        self.db_path = db_path
        self.source = source
        conn = db.open_db(db_path)  # create and migrate eagerly
        try:
            backfill_index(conn)
        finally:
            conn.close()

    def _conn(self) -> sqlite3.Connection:
        return db.open_db(self.db_path)

    # ----- persistence helpers -------------------------------------------------------------

    def _upsert_video(
        self, conn: sqlite3.Connection, video_id: str, meta: VideoMetadata | None, channel_id: str | None = None
    ) -> None:
        conn.execute(
            "INSERT INTO video (video_id, created_at) VALUES (?, ?) ON CONFLICT (video_id) DO NOTHING",
            (video_id, _now()),
        )
        if channel_id:
            conn.execute("UPDATE video SET channel_id = ? WHERE video_id = ?", (channel_id, video_id))
        if meta is not None:
            conn.execute(
                "UPDATE video SET title = ?, channel_name = ?, channel_url = ?, metadata_fetched_at = ?"
                " WHERE video_id = ?",
                (meta.title, meta.channel_name, meta.channel_url, _now(), video_id),
            )

    def _save_track(self, conn: sqlite3.Connection, video_id: str, track: FetchedTrack) -> tuple[int, bool]:
        """Store a fetched track. Identical content reuses the existing version; changes create a new one."""
        info, digest, now = track.info, _digest(track.cues), _now()
        with db.transaction(conn):
            row = conn.execute(
                "SELECT id FROM track_version WHERE video_id = ? AND language_code = ? AND origin = ? AND digest = ?",
                (video_id, info.language_code, info.origin, digest),
            ).fetchone()
            conn.execute(
                "UPDATE track_version SET is_current = 0 WHERE video_id = ? AND language_code = ? AND origin = ?",
                (video_id, info.language_code, info.origin),
            )
            if row:
                version_id = row["id"]
                conn.execute("UPDATE track_version SET is_current = 1, fetched_at = ? WHERE id = ?", (now, version_id))
                return version_id, False
            version_id = conn.execute(
                "INSERT INTO track_version (video_id, language_code, language_name, origin, source, digest,"
                " cue_count, is_current, fetched_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    video_id,
                    info.language_code,
                    info.language_name,
                    info.origin,
                    track.source,
                    digest,
                    len(track.cues),
                    now,
                    now,
                ),
            ).lastrowid
            conn.executemany(
                "INSERT INTO cue (version_id, idx, start_ms, end_ms, text) VALUES (?, ?, ?, ?, ?)",
                [(version_id, i, c.start_ms, c.end_ms, c.text) for i, c in enumerate(track.cues)],
            )
            # Indexed in the same transaction: a saved version is always searchable.
            index_version(conn, version_id, [c.text for c in track.cues])
            return version_id, True

    def _find_current(
        self, conn: sqlite3.Connection, video_id: str, language: str | None, origin: Origin | None
    ) -> sqlite3.Row | None:
        sql = "SELECT * FROM track_version WHERE video_id = ? AND is_current = 1"
        params: list = [video_id]
        if language:
            sql += " AND (lower(language_code) = lower(?) OR lower(language_code) LIKE lower(?) || '-%')"
            params += [language, language]
        if origin:
            sql += " AND origin = ?"
            params.append(origin)
        sql += " ORDER BY CASE origin WHEN 'creator' THEN 0 WHEN 'file' THEN 1 ELSE 2 END, fetched_at DESC LIMIT 1"
        return conn.execute(sql, params).fetchone()

    def _version_row(self, conn: sqlite3.Connection, version_id: int) -> sqlite3.Row:
        row = conn.execute(
            "SELECT tv.*, v.title, v.channel_name FROM track_version tv JOIN video v USING (video_id) WHERE tv.id = ?",
            (version_id,),
        ).fetchone()
        if row is None:
            raise TubeKirokuError(
                "cursor_invalid", "That transcript version no longer exists. Request the transcript again."
            )
        return row

    def _segments(
        self, conn: sqlite3.Connection, video_id: str, version_id: int, sql_tail: str, params
    ) -> list[Segment]:
        rows = conn.execute(
            f"SELECT idx, start_ms, end_ms, text FROM cue WHERE version_id = ? {sql_tail}",
            (version_id, *params),
        ).fetchall()
        return [
            Segment(
                id=f"s{r['idx']}",
                start_ms=r["start_ms"],
                end_ms=r["end_ms"],
                text=r["text"],
                url=watch_url(video_id, r["start_ms"]) if r["start_ms"] is not None else None,
            )
            for r in rows
        ]

    # ----- operations used by tools ----------------------------------------------------------

    def ensure_transcript(
        self,
        video_id: str,
        language: str | None = None,
        origin: Origin | None = None,
        refresh: bool = False,
        *,
        meta: VideoMetadata | None = None,
        channel_id: str | None = None,
    ) -> tuple[int, bool]:
        """Return (version ID, reused). Fetches from the source on a miss or when refresh is requested.

        `meta` lets callers that already know the title (channel listings) skip the metadata request.
        """
        conn = self._conn()
        try:
            if not refresh and (row := self._find_current(conn, video_id, language, origin)):
                if channel_id:
                    conn.execute("UPDATE video SET channel_id = ? WHERE video_id = ?", (channel_id, video_id))
                return row["id"], True
            track = self.source.fetch_transcript(video_id, language, origin)
            if not track.cues:
                raise TubeKirokuError(
                    "empty_track",
                    "The caption track came back empty. It was not saved; try again later.",
                    retryable=True,
                )
            if meta is None:
                known = conn.execute("SELECT metadata_fetched_at FROM video WHERE video_id = ?", (video_id,)).fetchone()
                meta = None if known and known[0] else self.source.fetch_metadata(video_id)
            self._upsert_video(conn, video_id, meta, channel_id)
            return self._save_track(conn, video_id, track)[0], False
        finally:
            conn.close()

    def save_supplied_track(self, video_id: str, track: FetchedTrack, title: str | None = None) -> tuple[int, bool]:
        """Save a user-supplied transcript (origin 'file'). Returns (version ID, created)."""
        if not track.cues:
            raise TubeKirokuError("invalid_input", "The transcript has no text.")
        conn = self._conn()
        try:
            known = conn.execute("SELECT metadata_fetched_at FROM video WHERE video_id = ?", (video_id,)).fetchone()
            if title:
                meta = VideoMetadata(title, None, None)
            else:
                meta = None if known and known[0] else self.source.fetch_metadata(video_id)
            if title and known:
                conn.execute("UPDATE video SET title = ? WHERE video_id = ?", (title, video_id))
                meta = None
            self._upsert_video(conn, video_id, meta)
            return self._save_track(conn, video_id, track)
        finally:
            conn.close()

    def get_transcript(
        self,
        video: str | None = None,
        language: str | None = None,
        origin: Origin | None = None,
        cursor: str | None = None,
        fmt: Format = "segments",
        max_segments: int | None = None,
        max_chars: int = 30_000,
        refresh: bool = False,
    ) -> TranscriptPage:
        if cursor:
            version_id, offset, fmt, cursor_page = decode_cursor(cursor)
            max_segments = max_segments or cursor_page
        else:
            if not video:
                raise TubeKirokuError("invalid_input", "Provide a video URL or ID, or a cursor.")
            version_id, _ = self.ensure_transcript(parse_video_id(video), language, origin, refresh)
            offset = 0
        max_segments = max_segments or DEFAULT_PAGE_SEGMENTS
        conn = self._conn()
        try:
            row = self._version_row(conn, version_id)
            if video and cursor and parse_video_id(video) != row["video_id"]:
                raise TubeKirokuError("cursor_invalid", "Cursor belongs to a different video.")
            candidates = self._segments(
                conn, row["video_id"], version_id, "AND idx >= ? ORDER BY idx LIMIT ?", (offset, max_segments)
            )
        finally:
            conn.close()
        page: list[Segment] = []
        used = 0
        for seg in candidates:
            cost = len(seg.text) + (90 if fmt == "segments" else 1)
            if page and used + cost > max_chars:
                break
            page.append(seg)
            used += cost
        next_offset = offset + len(page)
        done = next_offset >= row["cue_count"]
        return TranscriptPage(
            video_id=row["video_id"],
            title=row["title"],
            channel_name=row["channel_name"],
            version=version_label(version_id),
            language=row["language_code"],
            language_name=row["language_name"],
            origin=row["origin"],
            total_segments=row["cue_count"],
            offset=offset,
            segments=page if fmt == "segments" else None,
            text=render_text(page) if fmt == "text" else None,
            end_of_transcript=done,
            next_cursor=None if done else encode_cursor(version_id, next_offset, fmt, max_segments),
        )

    def get_segment(
        self,
        version: str | None = None,
        video: str | None = None,
        language: str | None = None,
        start_ms: int = 0,
        end_ms: int | None = None,
        context_ms: int = 15_000,
    ) -> SegmentWindow:
        if version:
            version_id = parse_version_label(version)
        elif video:
            version_id, _ = self.ensure_transcript(parse_video_id(video), language)
        else:
            raise TubeKirokuError("invalid_input", "Provide a version or a video.")
        end_ms = start_ms + 60_000 if end_ms is None else end_ms
        if end_ms < start_ms:
            raise TubeKirokuError("invalid_input", "end_ms must not be before start_ms.")
        lo, hi = max(start_ms - context_ms, 0), end_ms + context_ms
        conn = self._conn()
        try:
            row = self._version_row(conn, version_id)
            segs = self._segments(
                conn,
                row["video_id"],
                version_id,
                "AND start_ms IS NOT NULL AND coalesce(end_ms, start_ms) >= ? AND start_ms <= ? ORDER BY idx LIMIT ?",
                (lo, hi, SEGMENT_WINDOW_LIMIT + 1),
            )
        finally:
            conn.close()
        return SegmentWindow(
            video_id=row["video_id"],
            title=row["title"],
            version=version_label(version_id),
            language=row["language_code"],
            origin=row["origin"],
            start_ms=lo,
            end_ms=hi,
            segments=segs[:SEGMENT_WINDOW_LIMIT],
            truncated=len(segs) > SEGMENT_WINDOW_LIMIT,
        )

    def get_video_info(self, video: str, refresh: bool = False) -> VideoInfo:
        video_id = parse_video_id(video)
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM video WHERE video_id = ?", (video_id,)).fetchone()
            if refresh or row is None or row["metadata_fetched_at"] is None:
                meta = self.source.fetch_metadata(video_id)
                if meta is None and row is None:
                    raise TubeKirokuError("video_unavailable", f"Video {video_id} was not found or is private.")
                if meta is not None or row is not None:
                    with db.transaction(conn):
                        self._upsert_video(conn, video_id, meta)
                row = conn.execute("SELECT * FROM video WHERE video_id = ?", (video_id,)).fetchone()
            tracks = conn.execute(
                "SELECT * FROM track_version WHERE video_id = ? ORDER BY is_current DESC, fetched_at DESC",
                (video_id,),
            ).fetchall()
        finally:
            conn.close()
        return VideoInfo(
            video_id=video_id,
            url=watch_url(video_id),
            title=row["title"],
            channel_name=row["channel_name"],
            channel_url=row["channel_url"],
            saved_tracks=[
                SavedTrack(
                    version=version_label(t["id"]),
                    language=t["language_code"],
                    language_name=t["language_name"],
                    origin=t["origin"],
                    segment_count=t["cue_count"],
                    fetched_at=t["fetched_at"],
                    is_current=bool(t["is_current"]),
                )
                for t in tracks
            ],
        )

    def list_languages(self, video: str) -> LanguageList:
        video_id = parse_video_id(video)
        tracks = self.source.list_tracks(video_id)
        conn = self._conn()
        try:
            saved = {
                (r["language_code"], r["origin"])
                for r in conn.execute(
                    "SELECT language_code, origin FROM track_version WHERE video_id = ? AND is_current = 1",
                    (video_id,),
                )
            }
        finally:
            conn.close()
        return LanguageList(
            video_id=video_id,
            tracks=[
                LanguageTrack(
                    language=t.language_code,
                    language_name=t.language_name,
                    origin=t.origin,
                    saved=(t.language_code, t.origin) in saved,
                )
                for t in tracks
            ],
        )
