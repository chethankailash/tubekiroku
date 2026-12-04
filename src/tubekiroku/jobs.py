"""Durable channel import jobs.

A job lives in SQLite, independent of any conversation: closing the chat or restarting the server
keeps its progress. A background worker advances one unit of work per step (discover the channel's
uploads, or fetch one video), so a crash loses at most one step. A lease stops two server processes
sharing a library (say, Claude Desktop and Claude Code) from working on the same job at once.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import socket
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from tubekiroku import cursors, db
from tubekiroku.channels import Channels, summary
from tubekiroku.clock import Clock, iso, utcnow
from tubekiroku.errors import TubeKirokuError
from tubekiroku.library import Library, version_label
from tubekiroku.models import ImportResult, JobItem, JobList, JobStatus, JobTotals
from tubekiroku.sources.base import ChannelEntry, ChannelSource, VideoMetadata
from tubekiroku.urls import watch_url

log = logging.getLogger(__name__)

ACTIVE = ("queued", "discovering", "fetching")
ABSENT_CODES = {"no_captions", "language_unavailable"}
REQUEST_KEY_TTL = timedelta(hours=24)
Scope = Literal["latest", "all"]


@dataclass(frozen=True)
class JobConfig:
    fetch_delay_s: float = 1.5  # pause after each real fetch, to stay polite and avoid blocks
    max_attempts: int = 3
    retry_base_s: float = 30.0
    blocked_backoff_s: float = 60.0
    max_blocked: int = 5
    lease_s: float = 90.0
    discovery_batch: int = 100
    max_import: int = 1000


def _owner_alive(owner: str | None) -> bool:
    """Whether a lease holder may still be running. Only a process on this host can be proven dead."""
    if not owner:
        return False
    host, pid, _ = owner.split(":", 2)
    if host != socket.gethostname() or not pid.isdigit():
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def job_label(job_id: int) -> str:
    return f"job_{job_id}"


def parse_job_label(label: str) -> int:
    raw = label.removeprefix("job_")
    if raw.isdigit():
        return int(raw)
    raise TubeKirokuError("invalid_input", f"Not a job ID: {label!r}")


class Jobs:
    def __init__(
        self,
        db_path: Path,
        library: Library,
        channels: Channels,
        channel_source: ChannelSource,
        config: JobConfig | None = None,
        clock: Clock = utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.db_path = db_path
        self.library = library
        self.channels = channels
        self.channel_source = channel_source
        self.config = config or JobConfig()
        self.clock = clock
        self.sleep = sleep
        self.on_new_work: Callable[[], None] = lambda: None
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    def _conn(self) -> sqlite3.Connection:
        return db.open_db(self.db_path)

    def _now(self) -> str:
        return iso(self.clock())

    def _later(self, seconds: float) -> str:
        return iso(self.clock() + timedelta(seconds=seconds))

    # ----- creating jobs ---------------------------------------------------------------------

    def start_import(
        self,
        channel_ref: str,
        scope: Scope = "latest",
        limit: int = 25,
        language: str | None = None,
        confirm: bool = False,
        request_key: str | None = None,
        kind: Literal["import", "refresh"] = "import",
    ) -> ImportResult:
        meta = self.channels.resolve(channel_ref)
        cap = self.config.max_import
        limit = cap if scope == "all" else max(1, min(limit, cap))
        params = {"scope": scope, "limit": limit, "language": language}

        def result(status, message, estimate=None, job_id=None) -> ImportResult:
            estimate = estimate if estimate is not None else known_estimate
            return ImportResult(
                status=status,
                message=message,
                channel=summary(meta),
                scope=scope,
                limit=limit,
                language=language,
                estimated_uploads=estimate,
                will_import=min(limit, estimate) if estimate is not None else limit,
                job_id=job_label(job_id) if job_id else None,
            )

        conn = self._conn()
        try:
            known = conn.execute(
                "SELECT upload_count_estimate FROM channel WHERE channel_id = ?", (meta.channel_id,)
            ).fetchone()
            known_estimate = known[0] if known else None
            if request_key:
                row = conn.execute("SELECT * FROM job WHERE request_key = ?", (request_key,)).fetchone()
                if row:
                    same = row["channel_id"] == meta.channel_id and json.loads(row["params"]) == params
                    fresh = datetime.fromisoformat(row["created_at"]) + REQUEST_KEY_TTL > self.clock()
                    if not same:
                        raise TubeKirokuError(
                            "invalid_input", "request_key was already used for a different import. Use a new key."
                        )
                    if fresh:
                        return result("replayed", "This request was already submitted.", job_id=row["id"])
                    raise TubeKirokuError("invalid_input", "request_key has expired (24 h). Use a new key.")
            running = conn.execute(
                f"SELECT id FROM job WHERE channel_id = ? AND params = ? AND status IN {ACTIVE} ORDER BY id LIMIT 1",
                (meta.channel_id, json.dumps(params)),
            ).fetchone()
            if running:
                return result(
                    "already_running",
                    "An identical import is already running; check it with get_job_status.",
                    job_id=running["id"],
                )
        finally:
            conn.close()

        if not confirm:
            estimate = self.channel_source.list_uploads(meta.channel_id).count
            conn = self._conn()
            try:
                self.channels.upsert(conn, meta, estimate)
            finally:
                conn.close()
            n = min(limit, estimate) if estimate is not None else limit
            what = "all uploads" if scope == "all" else f"the latest {limit} uploads"
            message = (
                f"Preview only, nothing started. This would import {what} of {meta.title or meta.channel_id}"
                f" (about {n} videos, {estimate if estimate is not None else 'unknown'} uploads in total)."
                " Already saved transcripts are reused. Ask the user to confirm, then call again with confirm=true."
            )
            if scope == "all" and estimate is not None and estimate > cap:
                message += f" Note: imports are capped at {cap} videos (TUBEKIROKU_MAX_IMPORT)."
            return result("preview", message, estimate)

        now = self._now()
        conn = self._conn()
        try:
            with db.transaction(conn):
                job_id = conn.execute(
                    "INSERT INTO job (kind, channel_id, params, request_key, status, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, 'queued', ?, ?)",
                    (kind, meta.channel_id, json.dumps(params), request_key, now, now),
                ).lastrowid
        finally:
            conn.close()
        self.on_new_work()
        return result(
            "started",
            f"Import started as {job_label(job_id)}. It continues in the background, even if this chat ends."
            " Check progress with get_job_status; finished videos can be read right away.",
            job_id=job_id,
        )

    def refresh(self, channel_ref: str, confirm: bool = False, request_key: str | None = None) -> ImportResult:
        meta = self.channels.resolve(channel_ref)
        conn = self._conn()
        try:
            last = conn.execute(
                "SELECT params FROM job WHERE channel_id = ? ORDER BY id DESC LIMIT 1", (meta.channel_id,)
            ).fetchone()
        finally:
            conn.close()
        if not last:
            raise TubeKirokuError("not_found", "This channel has not been imported yet. Use import_channel first.")
        p = json.loads(last["params"])
        return self.start_import(
            meta.channel_id, p["scope"], p["limit"], p["language"], confirm, request_key, kind="refresh"
        )

    # ----- reading and controlling jobs --------------------------------------------------------

    def _job_row(self, conn: sqlite3.Connection, job_ref: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM job WHERE id = ?", (parse_job_label(job_ref),)).fetchone()
        if row is None:
            raise TubeKirokuError("not_found", f"No job {job_ref}.")
        return row

    def _totals(self, conn: sqlite3.Connection, job_id: int) -> JobTotals:
        counts = dict.fromkeys(("pending", "ready", "absent", "unavailable", "retry", "failed"), 0)
        for status, n in conn.execute(
            "SELECT status, count(*) FROM job_item WHERE job_id = ? GROUP BY status", (job_id,)
        ):
            counts[status] = n
        reused = conn.execute(
            "SELECT count(*) FROM job_item WHERE job_id = ? AND status = 'ready' AND reused = 1", (job_id,)
        ).fetchone()[0]
        return JobTotals(discovered=sum(counts.values()), reused=reused, **counts)

    @staticmethod
    def _guidance(row: sqlite3.Row, t: JobTotals) -> str:
        status = row["status"]
        done = t.ready + t.absent + t.unavailable + t.failed
        if status in ("queued", "discovering"):
            return "Listing the channel's uploads. Check again in a few seconds."
        if status == "fetching":
            text = (
                f"Fetching transcripts: {done} of {t.discovered} processed, {t.ready} ready."
                " Ready videos can already be read with get_transcript. Check again later."
            )
            if row["next_run_at"] and row["error_code"] == "blocked":
                text += f" Paused until {row['next_run_at']} because YouTube is rate-limiting this network."
            return text
        if status == "completed":
            return f"Done: all {t.ready} transcripts are saved. Read them with get_transcript."
        if status == "completed_with_issues":
            parts = [f"{t.ready} ready"]
            if t.absent:
                parts.append(f"{t.absent} have no usable captions")
            if t.unavailable:
                parts.append(f"{t.unavailable} are private or removed")
            if t.failed:
                parts.append(f"{t.failed} failed after retries (call retry_job to try them again)")
            return "Finished: " + ", ".join(parts) + "."
        if status == "failed":
            return f"Stopped: {row['error_message']} Progress is kept; call retry_job to resume."
        return "Cancelled. Progress is kept; call retry_job to resume."

    def status(
        self, job_ref: str, item_status: list[str] | None = None, cursor: str | None = None, limit: int = 25
    ) -> JobStatus:
        offset = 0
        if cursor:
            data = cursors.decode(cursor, ("j", "o"))
            job_ref, offset, item_status = job_label(data["j"]), int(data["o"]), data.get("s")
        conn = self._conn()
        try:
            row = self._job_row(conn, job_ref)
            totals = self._totals(conn, row["id"])
            channel = self.channels.get(conn, row["channel_id"])
            sql = "SELECT * FROM job_item WHERE job_id = ?"
            args: list[Any] = [row["id"]]
            if item_status:
                sql += f" AND status IN ({','.join('?' * len(item_status))})"
                args += item_status
            items = conn.execute(sql + " ORDER BY position LIMIT ? OFFSET ?", (*args, limit + 1, offset)).fetchall()
        finally:
            conn.close()
        params = json.loads(row["params"])
        has_more, items = limit > 0 and len(items) > limit, items[:limit]
        return JobStatus(
            job_id=job_label(row["id"]),
            kind=row["kind"],
            status=row["status"],
            channel=summary(channel),
            scope=params["scope"],
            limit=params["limit"],
            language=params["language"],
            discovery_complete=bool(row["discovery_complete"]),
            totals=totals,
            guidance=self._guidance(row, totals),
            error_code=row["error_code"],
            error_message=row["error_message"],
            next_run_at=row["next_run_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            finished_at=row["finished_at"],
            items=[
                JobItem(
                    position=i["position"],
                    video_id=i["video_id"],
                    title=i["title"],
                    status=i["status"],
                    attempts=i["attempts"],
                    version=version_label(i["version_id"]) if i["version_id"] else None,
                    error_code=i["error_code"],
                    error_message=i["error_message"],
                    url=watch_url(i["video_id"]),
                )
                for i in items
            ],
            next_cursor=cursors.encode({"j": row["id"], "o": offset + limit, "s": item_status}) if has_more else None,
        )

    def list_jobs(self, limit: int = 20) -> JobList:
        conn = self._conn()
        try:
            ids = [r[0] for r in conn.execute("SELECT id FROM job ORDER BY id DESC LIMIT ?", (limit,))]
        finally:
            conn.close()
        return JobList(jobs=[self.status(job_label(i), limit=0) for i in ids])

    def cancel(self, job_ref: str) -> JobStatus:
        conn = self._conn()
        try:
            row = self._job_row(conn, job_ref)
            if row["status"] in ACTIVE:
                now = self._now()
                conn.execute(
                    "UPDATE job SET status = 'cancelled', finished_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, row["id"]),
                )
        finally:
            conn.close()
        return self.status(job_ref, limit=0)

    def retry(self, job_ref: str) -> JobStatus:
        """Resume a stopped job and give failed or waiting items a fresh set of attempts."""
        now = self._now()
        conn = self._conn()
        try:
            row = self._job_row(conn, job_ref)
            retryable = conn.execute(
                "SELECT count(*) FROM job_item WHERE job_id = ? AND status IN ('failed', 'retry')", (row["id"],)
            ).fetchone()[0]
            if row["status"] == "completed" and not retryable:
                return self.status(job_ref, limit=0)  # nothing to retry; keep the finished job as it is
            with db.transaction(conn):
                conn.execute(
                    "UPDATE job_item SET status = 'pending', attempts = 0, next_attempt_at = NULL, updated_at = ?"
                    " WHERE job_id = ? AND status IN ('failed', 'retry')",
                    (now, row["id"]),
                )
                conn.execute(
                    "UPDATE job SET status = CASE WHEN discovery_complete THEN 'fetching' ELSE 'queued' END,"
                    " error_code = NULL, error_message = NULL, next_run_at = NULL, consecutive_blocks = 0,"
                    " finished_at = NULL, updated_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
        finally:
            conn.close()
        self.on_new_work()
        return self.status(job_ref, limit=0)

    # ----- the worker's unit of work -------------------------------------------------------------

    def step(self) -> bool:
        """Advance one runnable job by one unit of work. Returns False when nothing is runnable."""
        now = self._now()
        conn = self._conn()
        try:
            with db.transaction(conn):
                candidates = conn.execute(
                    f"SELECT * FROM job WHERE status IN {ACTIVE} AND (next_run_at IS NULL OR next_run_at <= ?)"
                    " ORDER BY id",
                    (now,),
                ).fetchall()
                row = next(
                    (
                        c
                        for c in candidates
                        if c["lease_until"] is None or c["lease_until"] <= now or not _owner_alive(c["lease_owner"])
                    ),
                    None,
                )
                if row is None:
                    return False
                conn.execute(
                    "UPDATE job SET lease_until = ?, lease_owner = ? WHERE id = ?",
                    (self._later(self.config.lease_s), self.owner, row["id"]),
                )
            try:
                if not row["discovery_complete"]:
                    self._discover(conn, row)
                else:
                    self._fetch_next(conn, row)
            except Exception as exc:  # noqa: BLE001 - a bug must not turn into a tight retry loop
                log.exception("Unexpected error in %s", job_label(row["id"]))
                self._job_error(
                    conn, row, TubeKirokuError("internal_error", f"Unexpected error: {exc}", retryable=True)
                )
            finally:
                conn.execute("UPDATE job SET lease_until = NULL, lease_owner = NULL WHERE id = ?", (row["id"],))
            return True
        finally:
            conn.close()

    def _set_job(self, conn: sqlite3.Connection, job_id: int, **fields: Any) -> None:
        fields["updated_at"] = self._now()
        assignments = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE job SET {assignments} WHERE id = ?", (*fields.values(), job_id))

    def _job_error(self, conn: sqlite3.Connection, row: sqlite3.Row, exc: TubeKirokuError) -> None:
        """Back off on temporary failures; stop the job on permanent ones or too many blocks."""
        failures = row["consecutive_blocks"] + 1
        if exc.retryable and failures < self.config.max_blocked:
            delay = self.config.blocked_backoff_s * 2 ** (failures - 1)
            self._set_job(
                conn,
                row["id"],
                consecutive_blocks=failures,
                next_run_at=self._later(delay),
                error_code=exc.code,
                error_message=exc.message,
            )
        else:
            self._set_job(
                conn,
                row["id"],
                status="failed",
                error_code=exc.code,
                error_message=exc.message,
                finished_at=self._now(),
            )

    def _discover(self, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        params = json.loads(row["params"])
        started = self._now()
        self._set_job(conn, row["id"], status="discovering", discovery_started_at=started)
        try:
            listing = self.channel_source.list_uploads(row["channel_id"])
            conn.execute(
                "UPDATE channel SET upload_count_estimate = coalesce(?, upload_count_estimate) WHERE channel_id = ?",
                (listing.count, row["channel_id"]),
            )
            seen = 0
            batch: list[tuple[int, ChannelEntry]] = []
            for position, entry in enumerate(itertools.islice(listing.entries, params["limit"])):
                batch.append((position, entry))
                seen += 1
                if len(batch) >= self.config.discovery_batch:
                    self._save_discovered(conn, row, batch)
                    batch = []
            self._save_discovered(conn, row, batch)
        except TubeKirokuError as exc:
            # Discovery is idempotent: the next attempt re-lists and merges by video ID.
            self._job_error(conn, row, exc)
            return
        with db.transaction(conn):
            if params["scope"] == "all" and seen < params["limit"]:
                # The full upload list was seen: anything not in it was removed or made private.
                conn.execute(
                    "UPDATE channel_video SET removed_at = ? WHERE channel_id = ? AND last_seen_at < ?"
                    " AND removed_at IS NULL",
                    (self._now(), row["channel_id"], started),
                )
            self._set_job(
                conn,
                row["id"],
                status="fetching",
                discovery_complete=1,
                consecutive_blocks=0,
                error_code=None,
                error_message=None,
                next_run_at=None,
            )

    def _save_discovered(
        self, conn: sqlite3.Connection, row: sqlite3.Row, batch: list[tuple[int, ChannelEntry]]
    ) -> None:
        if not batch:
            return
        now = self._now()
        with db.transaction(conn):
            conn.executemany(
                "INSERT INTO channel_video (channel_id, video_id, position, title, duration_s, first_seen_at,"
                " last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (channel_id, video_id) DO UPDATE SET"
                " position = excluded.position, title = coalesce(excluded.title, title),"
                " duration_s = coalesce(excluded.duration_s, duration_s), last_seen_at = excluded.last_seen_at,"
                " removed_at = NULL",
                [(row["channel_id"], e.video_id, pos, e.title, e.duration_s, now, now) for pos, e in batch],
            )
            conn.executemany(
                "INSERT INTO job_item (job_id, video_id, position, title, status, updated_at)"
                " VALUES (?, ?, ?, ?, 'pending', ?) ON CONFLICT (job_id, video_id) DO UPDATE SET"
                " position = excluded.position, title = coalesce(excluded.title, title)",
                [(row["id"], e.video_id, pos, e.title, now) for pos, e in batch],
            )
            conn.execute("UPDATE job SET lease_until = ? WHERE id = ?", (self._later(self.config.lease_s), row["id"]))

    def _fetch_next(self, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        now = self._now()
        item = conn.execute(
            "SELECT * FROM job_item WHERE job_id = ? AND (status = 'pending' OR (status = 'retry'"
            " AND next_attempt_at <= ?)) ORDER BY position LIMIT 1",
            (row["id"], now),
        ).fetchone()
        if item is None:
            waiting = conn.execute(
                "SELECT min(next_attempt_at) FROM job_item WHERE job_id = ? AND status = 'retry'", (row["id"],)
            ).fetchone()[0]
            if waiting:
                self._set_job(conn, row["id"], next_run_at=waiting)
                return
            t = self._totals(conn, row["id"])
            final = "completed_with_issues" if (t.absent or t.unavailable or t.failed) else "completed"
            self._set_job(conn, row["id"], status=final, finished_at=now, next_run_at=None)
            return

        params = json.loads(row["params"])
        channel = self.channels.get(conn, row["channel_id"])
        meta = VideoMetadata(item["title"], channel["title"], channel["url"]) if item["title"] else None
        try:
            version_id, reused = self.library.ensure_transcript(
                item["video_id"], params["language"], meta=meta, channel_id=row["channel_id"]
            )
        except TubeKirokuError as exc:
            if exc.code == "blocked":
                # A network-wide condition, not this video's fault: pause the job, keep the item pending.
                self._job_error(conn, row, exc)
                return
            attempts = item["attempts"] + 1
            if exc.code in ABSENT_CODES:
                status, next_at = "absent", None
            elif exc.code == "video_unavailable":
                status, next_at = "unavailable", None
            elif exc.retryable and attempts < self.config.max_attempts:
                status, next_at = "retry", self._later(self.config.retry_base_s * 2 ** (attempts - 1))
            else:
                status, next_at = "failed", None
            conn.execute(
                "UPDATE job_item SET status = ?, attempts = ?, next_attempt_at = ?, error_code = ?, error_message = ?,"
                " updated_at = ? WHERE job_id = ? AND video_id = ?",
                (status, attempts, next_at, exc.code, exc.message, now, row["id"], item["video_id"]),
            )
            self._set_job(conn, row["id"], consecutive_blocks=0)
            self.sleep(self.config.fetch_delay_s)
            return
        conn.execute(
            "UPDATE job_item SET status = 'ready', reused = ?, version_id = ?, attempts = attempts + ?,"
            " next_attempt_at = NULL, error_code = NULL, error_message = NULL, updated_at = ?"
            " WHERE job_id = ? AND video_id = ?",
            (int(reused), version_id, 0 if reused else 1, now, row["id"], item["video_id"]),
        )
        self._set_job(conn, row["id"], consecutive_blocks=0, error_code=None, error_message=None)
        if not reused:
            self.sleep(self.config.fetch_delay_s)


class JobWorker:
    """Runs Jobs.step() on a daemon thread. Idle polling is cheap; new work wakes it immediately."""

    def __init__(self, jobs: Jobs, idle_s: float = 5.0) -> None:
        self.jobs = jobs
        self.idle_s = idle_s
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        jobs.on_new_work = self._wake.set

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="tubekiroku-jobs", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            try:
                worked = self.jobs.step()
            except Exception:  # noqa: BLE001 - keep the worker alive; the job stays leased until expiry
                log.exception("Job step failed")
                worked = False
            if not worked:
                self._wake.wait(self.idle_s)
                self._wake.clear()
