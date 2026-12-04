"""Channel resolution, listing and saved-collection queries."""

from __future__ import annotations

import itertools
import sqlite3
from pathlib import Path

from tubekiroku import cursors, db
from tubekiroku.clock import Clock, iso, utcnow
from tubekiroku.errors import TubeKirokuError
from tubekiroku.models import (
    ChannelInfo,
    ChannelSummary,
    ChannelVideo,
    ChannelVideoPage,
    SavedChannel,
    SavedChannelList,
)
from tubekiroku.sources.base import ChannelMeta, ChannelSource
from tubekiroku.urls import CHANNEL_ID_RE, channel_page_url, watch_url


def summary(row: sqlite3.Row | ChannelMeta) -> ChannelSummary:
    get = (lambda k: row[k]) if isinstance(row, sqlite3.Row) else (lambda k: getattr(row, k))
    return ChannelSummary(channel_id=get("channel_id"), title=get("title"), handle=get("handle"), url=get("url"))


class Channels:
    def __init__(self, db_path: Path, source: ChannelSource, clock: Clock = utcnow) -> None:
        self.db_path = db_path
        self.source = source
        self.clock = clock

    def _conn(self) -> sqlite3.Connection:
        return db.open_db(self.db_path)

    def upsert(self, conn: sqlite3.Connection, meta: ChannelMeta, count: int | None = None) -> None:
        now = iso(self.clock())
        conn.execute(
            "INSERT INTO channel (channel_id, title, handle, url, upload_count_estimate, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (channel_id) DO UPDATE SET"
            " title = coalesce(excluded.title, title), handle = coalesce(excluded.handle, handle),"
            " upload_count_estimate = coalesce(excluded.upload_count_estimate, upload_count_estimate),"
            " updated_at = excluded.updated_at",
            (meta.channel_id, meta.title, meta.handle, meta.url, count, now, now),
        )

    def resolve(self, ref: str) -> ChannelMeta:
        """Resolve a channel URL, @handle or ID. Known channels are answered from the library."""
        page_url = channel_page_url(ref)
        tail = page_url.rsplit("/", 1)[-1]
        conn = self._conn()
        try:
            if CHANNEL_ID_RE.match(tail):
                row = conn.execute("SELECT * FROM channel WHERE channel_id = ?", (tail,)).fetchone()
            elif tail.startswith("@"):
                row = conn.execute("SELECT * FROM channel WHERE lower(handle) = lower(?)", (tail,)).fetchone()
            else:
                row = None
            if row:
                return ChannelMeta(row["channel_id"], row["title"], row["handle"], row["url"])
            meta = self.source.resolve_channel(page_url)
            self.upsert(conn, meta)
            return meta
        finally:
            conn.close()

    def get(self, conn: sqlite3.Connection, channel_id: str) -> sqlite3.Row:
        return conn.execute("SELECT * FROM channel WHERE channel_id = ?", (channel_id,)).fetchone()

    @staticmethod
    def stats(conn: sqlite3.Connection, channel_id: str) -> tuple[int, int, sqlite3.Row | None]:
        known, saved = conn.execute(
            "SELECT count(*), count(DISTINCT tv.video_id) FROM channel_video cv"
            " LEFT JOIN track_version tv ON tv.video_id = cv.video_id AND tv.is_current = 1"
            " WHERE cv.channel_id = ? AND cv.removed_at IS NULL",
            (channel_id,),
        ).fetchone()
        last = conn.execute(
            "SELECT id, status, created_at FROM job WHERE channel_id = ? ORDER BY id DESC LIMIT 1", (channel_id,)
        ).fetchone()
        return known, saved, last

    def info(self, ref: str) -> ChannelInfo:
        meta = self.resolve(ref)
        count = self.source.list_uploads(meta.channel_id).count
        conn = self._conn()
        try:
            self.upsert(conn, meta, count)
            known, saved, last = self.stats(conn, meta.channel_id)
            row = self.get(conn, meta.channel_id)
        finally:
            conn.close()
        return ChannelInfo(
            **summary(row).model_dump(),
            estimated_uploads=count,
            known_videos=known,
            saved_transcripts=saved,
            last_job=f"job_{last['id']}" if last else None,
            last_job_status=last["status"] if last else None,
        )

    def list_videos(self, ref: str | None, cursor: str | None, limit: int = 50) -> ChannelVideoPage:
        if cursor:
            data = cursors.decode(cursor, ("c", "o"))
            meta, offset = self.resolve(data["c"]), int(data["o"])
        elif ref:
            meta, offset = self.resolve(ref), 0
        else:
            raise TubeKirokuError("invalid_input", "Provide a channel or a cursor.")
        listing = self.source.list_uploads(meta.channel_id)
        page = list(itertools.islice(listing.entries, offset, offset + limit + 1))
        has_more, page = len(page) > limit, page[:limit]
        conn = self._conn()
        try:
            ids = [e.video_id for e in page]
            marks = ",".join("?" * len(ids))
            saved = {
                r[0]
                for r in conn.execute(
                    f"SELECT DISTINCT video_id FROM track_version WHERE is_current = 1 AND video_id IN ({marks})", ids
                )
            }
            self.upsert(conn, meta, listing.count)
        finally:
            conn.close()
        return ChannelVideoPage(
            channel=summary(meta),
            estimated_uploads=listing.count,
            offset=offset,
            videos=[
                ChannelVideo(
                    position=offset + i,
                    video_id=e.video_id,
                    title=e.title,
                    duration_s=e.duration_s,
                    url=watch_url(e.video_id),
                    transcript_saved=e.video_id in saved,
                )
                for i, e in enumerate(page)
            ],
            next_cursor=cursors.encode({"c": meta.channel_id, "o": offset + len(page)}) if has_more else None,
        )

    def saved(self) -> SavedChannelList:
        conn = self._conn()
        try:
            rows = conn.execute("SELECT * FROM channel ORDER BY updated_at DESC").fetchall()
            channels = []
            for row in rows:
                known, saved, last = self.stats(conn, row["channel_id"])
                if not known and not last:
                    continue  # resolved but never imported
                channels.append(
                    SavedChannel(
                        **summary(row).model_dump(),
                        known_videos=known,
                        saved_transcripts=saved,
                        last_job=f"job_{last['id']}" if last else None,
                        last_job_status=last["status"] if last else None,
                        last_job_at=last["created_at"] if last else None,
                    )
                )
        finally:
            conn.close()
        return SavedChannelList(channels=channels)
