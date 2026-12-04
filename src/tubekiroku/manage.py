"""Library management: list saved videos, import supplied transcripts, delete videos and channels."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import get_args

from tubekiroku import cursors, db
from tubekiroku.channels import Channels, summary
from tubekiroku.clock import Clock, iso, utcnow
from tubekiroku.errors import TubeKirokuError
from tubekiroku.library import Library, best_current_version, parse_version_label, version_label
from tubekiroku.models import DeleteResult, FileImportResult, SavedVideo, SavedVideoList
from tubekiroku.sources.base import FetchedTrack, TrackInfo
from tubekiroku.sources.files import FileFormat, detect_format, parse_transcript, read_inbox_file
from tubekiroku.urls import parse_video_id, watch_url

ACTIVE = ("queued", "discovering", "fetching")


class Manager:
    def __init__(
        self, db_path: Path, library: Library, channels: Channels, import_dir: Path, clock: Clock = utcnow
    ) -> None:
        self.db_path = db_path
        self.library = library
        self.channels = channels
        self.import_dir = import_dir
        self.clock = clock

    def _conn(self) -> sqlite3.Connection:
        return db.open_db(self.db_path)

    # ----- read ----------------------------------------------------------------------------------

    def list_videos(self, channel: str | None = None, cursor: str | None = None, limit: int = 50) -> SavedVideoList:
        offset = 0
        if cursor:
            data = cursors.decode(cursor, ("o",))
            offset, channel = int(data["o"]), data.get("c")
        channel_id = self.channels.resolve(channel).channel_id if channel else None
        where = "EXISTS (SELECT 1 FROM track_version tv WHERE tv.video_id = v.video_id AND tv.is_current = 1)"
        args: list = []
        if channel_id:
            where += " AND v.video_id IN (SELECT video_id FROM channel_video WHERE channel_id = ?)"
            args.append(channel_id)
        conn = self._conn()
        try:
            total = conn.execute(f"SELECT count(*) FROM video v WHERE {where}", args).fetchone()[0]
            rows = conn.execute(
                f"SELECT v.* FROM video v WHERE {where} ORDER BY (SELECT max(fetched_at) FROM track_version tv"
                " WHERE tv.video_id = v.video_id) DESC, v.video_id LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
            videos = []
            for r in rows:
                best = best_current_version(conn, r["video_id"])
                tracks = [
                    f"{t[0]}/{t[1]}"
                    for t in conn.execute(
                        "SELECT language_code, origin FROM track_version WHERE video_id = ? AND is_current = 1"
                        " ORDER BY language_code, origin",
                        (r["video_id"],),
                    )
                ]
                videos.append(
                    SavedVideo(
                        video_id=r["video_id"],
                        title=r["title"],
                        channel_name=r["channel_name"],
                        url=watch_url(r["video_id"]),
                        tracks=tracks,
                        segments=best["cue_count"] if best else 0,
                        fetched_at=best["fetched_at"] if best else None,
                    )
                )
        finally:
            conn.close()
        more = offset + limit < total
        return SavedVideoList(
            videos=videos,
            total=total,
            next_cursor=cursors.encode({"o": offset + limit, "c": channel}) if more else None,
        )

    # ----- create ------------------------------------------------------------------------------

    def import_file(
        self,
        video: str,
        file: str | None = None,
        content: str | None = None,
        fmt: FileFormat | None = None,
        language: str | None = None,
        title: str | None = None,
    ) -> FileImportResult:
        video_id = parse_video_id(video)
        if (file is None) == (content is None):
            raise TubeKirokuError("invalid_input", "Provide exactly one of file (in the import folder) or content.")
        if file is not None:
            text, name = read_inbox_file(self.import_dir, file)
            source = f"file:{name}"
        else:
            text, name, source = content, None, "file:pasted"
        if fmt is not None and fmt not in get_args(FileFormat):
            raise TubeKirokuError("invalid_input", f"Unknown format {fmt!r}.")
        fmt = fmt or detect_format(text, name)
        cues = parse_transcript(text, fmt)
        lang = (language or "und").strip()
        version_id, created = self.library.save_supplied_track(
            video_id, FetchedTrack(TrackInfo(lang, None, "file"), cues, source), title
        )
        timed = any(c.start_ms is not None for c in cues)
        conn = self._conn()
        try:
            stored_title = conn.execute("SELECT title FROM video WHERE video_id = ?", (video_id,)).fetchone()[0]
        finally:
            conn.close()
        message = (
            f"Saved {len(cues)} segments as {version_label(version_id)}; it is now searchable."
            if created
            else f"Identical to the saved {version_label(version_id)}; nothing changed."
        )
        if not timed:
            message += " Plain text has no timing, so passages from it carry no timestamps or jump links."
        if lang == "und":
            message += " Language was not given; pass language to label it."
        return FileImportResult(
            status="saved" if created else "unchanged",
            video_id=video_id,
            title=stored_title,
            version=version_label(version_id),
            language=lang,
            format=fmt,
            segments=len(cues),
            timed=timed,
            source=source,
            message=message,
        )

    # ----- delete ------------------------------------------------------------------------------

    def _active_job_with(self, conn: sqlite3.Connection, video_id: str) -> int | None:
        row = conn.execute(
            f"SELECT j.id FROM job_item ji JOIN job j ON j.id = ji.job_id WHERE ji.video_id = ?"
            f" AND ji.status IN ('pending', 'retry') AND j.status IN {ACTIVE} LIMIT 1",
            (video_id,),
        ).fetchone()
        return row[0] if row else None

    @staticmethod
    def _checkpoint(conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # flush deleted pages out of the write-ahead log

    def delete_video(self, video: str, version: str | None = None, confirm: bool = False) -> DeleteResult:
        video_id = parse_video_id(video)
        conn = self._conn()
        try:
            if version:
                row = conn.execute(
                    "SELECT * FROM track_version WHERE id = ? AND video_id = ?",
                    (parse_version_label(version), video_id),
                ).fetchone()
                if row is None:
                    raise TubeKirokuError("not_found", f"Video {video_id} has no version {version}.")
                rows = [row]
            else:
                rows = conn.execute("SELECT * FROM track_version WHERE video_id = ?", (video_id,)).fetchall()
                if not rows and not conn.execute("SELECT 1 FROM video WHERE video_id = ?", (video_id,)).fetchone():
                    raise TubeKirokuError("not_found", f"Video {video_id} is not in the library.")
            segments = sum(r["cue_count"] for r in rows)
            what = f"version {version} of {video_id}" if version else f"video {video_id}"
            if not confirm:
                return DeleteResult(
                    status="preview",
                    message=f"Would delete {what}: {len(rows)} transcript versions, {segments} segments, and their"
                    " search entries. Text already shown in a chat is not affected. Call again with confirm=true.",
                    videos=0 if version else 1,
                    versions=len(rows),
                    segments=segments,
                )
            if not version and (job := self._active_job_with(conn, video_id)):
                raise TubeKirokuError(
                    "invalid_input", f"Video {video_id} is still queued in job_{job}. Cancel that job first."
                )
            in_channel = conn.execute("SELECT 1 FROM channel_video WHERE video_id = ?", (video_id,)).fetchone()
            with db.transaction(conn):
                if version:
                    row = rows[0]
                    conn.execute("DELETE FROM track_version WHERE id = ?", (row["id"],))
                    if row["is_current"]:  # the newest remaining version of that track takes over
                        conn.execute(
                            "UPDATE track_version SET is_current = 1 WHERE id = (SELECT id FROM track_version"
                            " WHERE video_id = ? AND language_code = ? AND origin = ? ORDER BY fetched_at DESC, id DESC"
                            " LIMIT 1)",
                            (video_id, row["language_code"], row["origin"]),
                        )
                else:
                    conn.execute("DELETE FROM channel_video WHERE video_id = ?", (video_id,))
                    conn.execute("DELETE FROM video WHERE video_id = ?", (video_id,))
            self._checkpoint(conn)
        finally:
            conn.close()
        note = " A later refresh of its channel may save it again." if in_channel and not version else ""
        return DeleteResult(
            status="deleted",
            message=f"Deleted {what} ({len(rows)} versions, {segments} segments).{note}",
            videos=0 if version else 1,
            versions=len(rows),
            segments=segments,
        )

    def delete_channel(self, channel: str, delete_transcripts: bool = True, confirm: bool = False) -> DeleteResult:
        meta = self.channels.resolve(channel)
        cid = meta.channel_id
        conn = self._conn()
        try:
            video_ids = (
                [r[0] for r in conn.execute("SELECT video_id FROM video WHERE channel_id = ?", (cid,))]
                if delete_transcripts
                else []
            )
            marks = ",".join("?" * len(video_ids))
            versions, segments = (
                conn.execute(
                    f"SELECT count(*), coalesce(sum(cue_count), 0) FROM track_version WHERE video_id IN ({marks})",
                    video_ids,
                ).fetchone()
                if video_ids
                else (0, 0)
            )
            active = [
                f"job_{r[0]}"
                for r in conn.execute(f"SELECT id FROM job WHERE channel_id = ? AND status IN {ACTIVE}", (cid,))
            ]
            kept = "" if delete_transcripts else " Saved transcripts are kept."
            if not confirm:
                cancel = f" Running imports {', '.join(active)} would be cancelled." if active else ""
                return DeleteResult(
                    status="preview",
                    message=f"Would remove channel {meta.title or cid}, its import history and {len(video_ids)} saved"
                    f" videos ({versions} versions, {segments} segments).{kept}{cancel} Call again with confirm=true.",
                    videos=len(video_ids),
                    versions=versions,
                    segments=segments,
                    channel=summary(meta),
                    cancelled_jobs=active,
                )
            now = iso(self.clock())
            with db.transaction(conn):
                conn.execute(
                    f"UPDATE job SET status = 'cancelled', finished_at = ?, updated_at = ? WHERE channel_id = ?"
                    f" AND status IN {ACTIVE}",
                    (now, now, cid),
                )
                busy = conn.execute("SELECT 1 FROM job WHERE channel_id = ? AND lease_until > ?", (cid, now)).fetchone()
            if busy:
                raise TubeKirokuError(
                    "busy",
                    "Imports were cancelled, but one is finishing its current video. Try again in a few seconds.",
                    retryable=True,
                )
            with db.transaction(conn):
                if video_ids:
                    conn.execute(f"DELETE FROM video WHERE video_id IN ({marks})", video_ids)
                conn.execute("DELETE FROM channel WHERE channel_id = ?", (cid,))
            self._checkpoint(conn)
        finally:
            conn.close()
        return DeleteResult(
            status="deleted",
            message=f"Removed channel {meta.title or cid} and {len(video_ids)} saved videos.{kept}",
            videos=len(video_ids),
            versions=versions,
            segments=segments,
            channel=summary(meta),
            cancelled_jobs=active,
        )
