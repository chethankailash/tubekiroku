"""Export saved transcripts as Markdown or plain text: one combined file, or a ZIP with a manifest."""

from __future__ import annotations

import csv
import io
import os
import re
import sqlite3
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from tubekiroku import db
from tubekiroku.channels import Channels
from tubekiroku.clock import Clock, iso, utcnow
from tubekiroku.errors import TubeKirokuError
from tubekiroku.library import best_current_version, fmt_timestamp, paragraphs, version_label
from tubekiroku.models import ExportResult, Segment
from tubekiroku.urls import parse_video_id, watch_url

Format = Literal["markdown", "text"]
Layout = Literal["zip", "combined"]
MANIFEST_FIELDS = [
    "video_id",
    "title",
    "status",
    "language",
    "origin",
    "version",
    "segments",
    "timed",
    "fetched_at",
    "source",
    "url",
    "file",
]


def safe_filename(title: str | None, video_id: str, ext: str, max_len: int = 80) -> str:
    """'Title [videoID].ext', safe on Windows, macOS and Linux; the ID keeps same-title videos apart."""
    text = unicodedata.normalize("NFKC", title or "")
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', " ", text)
    text = " ".join(text.split()).strip(" .")[:max_len].rstrip(" .")
    return f"{text} [{video_id}]{ext}" if text else f"{video_id}{ext}"


def _slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-zA-Z0-9]+", "-", ascii_text).strip("-").lower()[:40] or "export"


@dataclass
class _Entry:
    video_id: str
    title: str | None
    channel_name: str | None
    status: str
    version: sqlite3.Row | None = None
    file: str = ""
    timed: bool | None = None


class Exporter:
    def __init__(self, db_path: Path, export_dir: Path, channels: Channels, clock: Clock = utcnow) -> None:
        self.db_path = db_path
        self.export_dir = export_dir
        self.channels = channels
        self.clock = clock

    def _select(self, conn, videos, channel_id, language) -> list[_Entry]:
        if channel_id:
            rows = conn.execute(
                "SELECT cv.video_id, coalesce(v.title, cv.title) AS title, v.channel_name FROM channel_video cv"
                " LEFT JOIN video v USING (video_id) WHERE cv.channel_id = ? AND cv.removed_at IS NULL"
                " ORDER BY cv.position",
                (channel_id,),
            ).fetchall()
        elif videos:
            ids = list(dict.fromkeys(parse_video_id(v) for v in videos))
            known = {
                r["video_id"]: r
                for r in conn.execute(
                    f"SELECT video_id, title, channel_name FROM video WHERE video_id IN ({','.join('?' * len(ids))})",
                    ids,
                )
            }
            rows = [known.get(i) or {"video_id": i, "title": None, "channel_name": None} for i in ids]
        else:
            rows = conn.execute(
                "SELECT v.video_id, v.title, v.channel_name FROM video v WHERE EXISTS (SELECT 1 FROM track_version tv"
                " WHERE tv.video_id = v.video_id AND tv.is_current = 1) ORDER BY v.channel_name, v.title"
            ).fetchall()
        entries = []
        for r in rows:
            version = best_current_version(conn, r["video_id"], language)
            entry = _Entry(r["video_id"], r["title"], r["channel_name"], "exported" if version else "", version)
            if not version:
                entry.status = self._missing_status(conn, r["video_id"], channel_id, language)
            entries.append(entry)
        return entries

    @staticmethod
    def _missing_status(conn, video_id, channel_id, language) -> str:
        if channel_id:
            item = conn.execute(
                "SELECT ji.status, ji.error_code FROM job_item ji JOIN job j ON j.id = ji.job_id"
                " WHERE j.channel_id = ? AND ji.video_id = ? ORDER BY j.id DESC LIMIT 1",
                (channel_id, video_id),
            ).fetchone()
            if item and item["status"] != "ready":
                return f"{item['status']}: {item['error_code']}" if item["error_code"] else item["status"]
        if language and best_current_version(conn, video_id):
            return f"no transcript in {language}"
        return "not saved"

    @staticmethod
    def _segments(conn, version_id: int) -> list[Segment]:
        return [
            Segment(id=f"s{r[0]}", start_ms=r[1], end_ms=r[2], text=r[3], url=None)
            for r in conn.execute(
                "SELECT idx, start_ms, end_ms, text FROM cue WHERE version_id = ? ORDER BY idx", (version_id,)
            )
        ]

    @staticmethod
    def _document(entry: _Entry, segments: list[Segment], fmt: Format, timestamps: bool) -> str:
        v = entry.version
        title = entry.title or entry.video_id
        meta = [
            ("Channel", entry.channel_name or "unknown"),
            ("URL", watch_url(entry.video_id)),
            ("Language", f"{v['language_code']} ({v['origin']} captions)"),
            ("Version", f"{version_label(v['id'])}, retrieved {v['fetched_at']}"),
            ("Source", v["source"]),
        ]
        paras = paragraphs(segments)
        if fmt == "markdown":
            head = f"# {title}\n\n" + "\n".join(f"- **{k}:** {val}" for k, val in meta)
            body = [
                f"[{fmt_timestamp(start)}]({watch_url(entry.video_id, start)}) {text}"
                if timestamps and start is not None
                else text
                for start, text in paras
            ]
        else:
            head = f"{title}\n{'=' * min(len(title), 80)}\n" + "\n".join(f"{k}: {val}" for k, val in meta)
            body = [
                f"[{fmt_timestamp(start)}] {text}" if timestamps and start is not None else text
                for start, text in paras
            ]
        return head + "\n\n" + "\n\n".join(body) + "\n"

    @staticmethod
    def _manifest(entries: list[_Entry]) -> str:
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=MANIFEST_FIELDS, lineterminator="\n")
        writer.writeheader()
        for e in entries:
            v = e.version
            writer.writerow(
                {
                    "video_id": e.video_id,
                    "title": e.title or "",
                    "status": e.status,
                    "language": v["language_code"] if v else "",
                    "origin": v["origin"] if v else "",
                    "version": version_label(v["id"]) if v else "",
                    "segments": v["cue_count"] if v else "",
                    "timed": "" if e.timed is None else ("yes" if e.timed else "no"),
                    "fetched_at": v["fetched_at"] if v else "",
                    "source": v["source"] if v else "",
                    "url": watch_url(e.video_id),
                    "file": e.file,
                }
            )
        return out.getvalue()

    def export(
        self,
        videos: list[str] | None = None,
        channel: str | None = None,
        language: str | None = None,
        fmt: Format = "markdown",
        layout: Layout = "zip",
        timestamps: bool = True,
    ) -> ExportResult:
        meta = self.channels.resolve(channel) if channel else None
        now = self.clock()
        conn = db.open_db(self.db_path)
        try:
            entries = self._select(conn, videos, meta.channel_id if meta else None, language)
            ready = [e for e in entries if e.version]
            if not ready:
                raise TubeKirokuError(
                    "not_found", "Nothing to export: no saved transcripts in this scope. Fetch or import first."
                )
            docs = {}
            for e in ready:
                segments = self._segments(conn, e.version["id"])
                e.timed = any(s.start_ms is not None for s in segments)
                docs[e.video_id] = (self._document(e, segments, fmt, timestamps), e.timed)
        finally:
            conn.close()

        ext = ".md" if fmt == "markdown" else ".txt"
        scope = (meta.handle or meta.title or meta.channel_id) if meta else ("videos" if videos else "library")
        name = f"tubekiroku-{_slug(scope)}-{now.strftime('%Y%m%d-%H%M%S')}"
        self.export_dir.mkdir(parents=True, exist_ok=True)
        missing = [e for e in entries if not e.version]

        if layout == "zip":
            path = self.export_dir / f"{name}.zip"
            used: set[str] = set()
            tmp = path.with_suffix(".zip.part")
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for e in ready:
                    e.file = safe_filename(e.title, e.video_id, ext)
                    while e.file.lower() in used:  # IDs differing only in case collide on macOS/Windows
                        e.file = f"_{e.file}"
                    used.add(e.file.lower())
                    zf.writestr(e.file, docs[e.video_id][0])
                zf.writestr("manifest.csv", self._manifest(entries))
            os.replace(tmp, path)
        else:
            path = self.export_dir / f"{name}{ext}"
            sep = "\n---\n\n" if fmt == "markdown" else "\n" + "-" * 72 + "\n\n"
            header_lines = [
                f"TubeKiroku export: {scope}",
                f"Created {iso(now)}. {len(ready)} transcripts" + (f", {len(missing)} missing:" if missing else "."),
                *[f"  - {e.title or e.video_id} ({e.video_id}): {e.status}" for e in missing],
            ]
            header = ("# " if fmt == "markdown" else "") + "\n".join(header_lines) + "\n\n"
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_text(header + sep + sep.join(docs[e.video_id][0] for e in ready), encoding="utf-8")
            os.replace(tmp, path)

        untimed = sum(1 for e in ready if not docs[e.video_id][1])
        message = f"Exported {len(ready)} transcripts to {path}."
        if missing:
            message += f" {len(missing)} videos in scope had no transcript" + (
                "; see manifest.csv." if layout == "zip" else "; listed at the top of the file."
            )
        if timestamps and untimed:
            message += f" {untimed} transcripts have no timing, so they carry no timestamps."
        return ExportResult(
            path=str(path),
            format=fmt,
            layout=layout,
            timestamps=timestamps,
            videos_exported=len(ready),
            videos_missing=len(missing),
            bytes=path.stat().st_size,
            message=message,
        )
