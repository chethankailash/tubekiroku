"""Structured tool results. Field names are part of the public contract: change them compatibly."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Origin = Literal["creator", "auto", "file", "unknown"]


class SavedTrack(BaseModel):
    version: str = Field(description="Immutable transcript version ID, used for citations and cursors.")
    language: str
    language_name: str | None
    origin: Origin
    segment_count: int
    fetched_at: str
    is_current: bool


class VideoInfo(BaseModel):
    video_id: str
    url: str
    title: str | None
    channel_name: str | None
    channel_url: str | None
    saved_tracks: list[SavedTrack]


class LanguageTrack(BaseModel):
    language: str
    language_name: str | None
    origin: Origin
    dubbed: bool = Field(False, description="YouTube's automatic translation for dubbing, not the spoken words.")
    saved: bool


class LanguageList(BaseModel):
    video_id: str
    tracks: list[LanguageTrack]


class Segment(BaseModel):
    id: str = Field(description="Cue ID within the version, e.g. 's17'. Stable for that version.")
    start_ms: int | None
    end_ms: int | None
    text: str
    url: str | None = Field(description="Watch link that jumps to this moment, when timing is known.")


class TranscriptPage(BaseModel):
    status: Literal["ready"] = "ready"
    video_id: str
    title: str | None
    channel_name: str | None
    version: str
    language: str
    language_name: str | None
    origin: Origin
    total_segments: int
    offset: int = Field(description="Index of the first segment on this page.")
    segments: list[Segment] | None = Field(None, description="Present when format='segments'.")
    text: str | None = Field(None, description="Present when format='text': '[mm:ss] ...' paragraphs.")
    end_of_transcript: bool = Field(description="True when this page reaches the final segment.")
    next_cursor: str | None = Field(description="Pass back to get_transcript to continue; null on the last page.")


class SegmentWindow(BaseModel):
    video_id: str
    title: str | None
    version: str
    language: str
    origin: Origin
    start_ms: int
    end_ms: int
    segments: list[Segment]
    truncated: bool = Field(description="True if the window held more segments than the response limit.")


# ----- channels ------------------------------------------------------------------------------

JobStatusName = Literal[
    "queued", "discovering", "fetching", "completed", "completed_with_issues", "failed", "cancelled"
]
ItemStatus = Literal["pending", "ready", "absent", "unavailable", "retry", "failed"]


class ChannelSummary(BaseModel):
    channel_id: str
    title: str | None
    handle: str | None
    url: str


class ChannelInfo(ChannelSummary):
    estimated_uploads: int | None = Field(description="Uploads YouTube reports, including Shorts and past streams.")
    known_videos: int = Field(description="Videos of this channel discovered by earlier imports.")
    saved_transcripts: int = Field(description="Of those, videos with a saved transcript.")
    last_job: str | None
    last_job_status: JobStatusName | None


class ChannelVideo(BaseModel):
    position: int = Field(description="0 is the newest upload.")
    video_id: str
    title: str | None
    duration_s: int | None
    url: str
    transcript_saved: bool


class ChannelVideoPage(BaseModel):
    channel: ChannelSummary
    estimated_uploads: int | None
    offset: int
    videos: list[ChannelVideo]
    next_cursor: str | None


class SavedChannel(ChannelSummary):
    known_videos: int
    saved_transcripts: int
    last_job: str | None
    last_job_status: JobStatusName | None
    last_job_at: str | None


class SavedChannelList(BaseModel):
    channels: list[SavedChannel]


# ----- jobs ----------------------------------------------------------------------------------


class ImportResult(BaseModel):
    status: Literal["preview", "started", "already_running", "replayed"]
    message: str
    channel: ChannelSummary
    scope: Literal["latest", "all"]
    limit: int
    language: str | None
    estimated_uploads: int | None
    will_import: int | None = Field(description="Upper bound on videos this import covers.")
    job_id: str | None = None


class JobTotals(BaseModel):
    discovered: int
    pending: int
    ready: int
    reused: int = Field(description="Ready items that used an already saved transcript.")
    absent: int = Field(description="The source confirmed there is no usable caption track.")
    unavailable: int = Field(description="Private, removed or otherwise unplayable videos.")
    retry: int = Field(description="Temporary failures waiting for another attempt.")
    failed: int = Field(description="Temporary failures that ran out of attempts.")


class JobItem(BaseModel):
    position: int
    video_id: str
    title: str | None
    status: ItemStatus
    attempts: int
    version: str | None
    error_code: str | None
    error_message: str | None
    url: str


class JobStatus(BaseModel):
    job_id: str
    kind: Literal["import", "refresh"]
    status: JobStatusName
    channel: ChannelSummary
    scope: Literal["latest", "all"]
    limit: int
    language: str | None
    discovery_complete: bool
    totals: JobTotals
    guidance: str = Field(description="What the assistant should do next.")
    error_code: str | None
    error_message: str | None
    next_run_at: str | None
    created_at: str
    updated_at: str
    finished_at: str | None
    items: list[JobItem]
    next_cursor: str | None


class JobList(BaseModel):
    jobs: list[JobStatus]


# ----- search --------------------------------------------------------------------------------


class SearchHit(BaseModel):
    video_id: str
    title: str | None
    channel_name: str | None
    version: str
    language: str
    timestamp: str = Field(description="Where the first matching words are spoken, e.g. '12:34'.")
    start_ms: int | None
    end_ms: int | None
    url: str | None = Field(description="Watch link that jumps to the match.")
    excerpt: str = Field(description="The matching passage; matched words are wrapped in **double asterisks**.")
    segment_ids: list[str] = Field(description="First and last cue of the passage within the version.")


class SearchCoverage(BaseModel):
    videos_in_scope: int = Field(description="Videos known in the searched scope.")
    searchable_videos: int = Field(description="Of those, videos with a saved, indexed transcript.")
    without_transcript: int
    active_jobs: list[str] = Field(description="Imports still adding videos to this scope.")


class SearchResult(BaseModel):
    query: str
    scope: str
    match: Literal["all", "any"] = Field(description="'all': every term matched. 'any': fell back to any term.")
    terms: list[str] = Field(description="Terms actually searched, after dropping filler words.")
    hits: list[SearchHit]
    coverage: SearchCoverage
    message: str
    next_cursor: str | None


# ----- library management --------------------------------------------------------------------


class SavedVideo(BaseModel):
    video_id: str
    title: str | None
    channel_name: str | None
    url: str
    tracks: list[str] = Field(description="Current tracks as 'language/origin', e.g. 'en/creator'.")
    segments: int = Field(description="Segments in the preferred current track.")
    fetched_at: str | None


class SavedVideoList(BaseModel):
    videos: list[SavedVideo]
    total: int
    next_cursor: str | None


class FileImportResult(BaseModel):
    status: Literal["saved", "unchanged"]
    video_id: str
    title: str | None
    version: str
    language: str
    origin: Literal["file"] = "file"
    format: Literal["srt", "vtt", "txt"]
    segments: int
    timed: bool = Field(description="False for plain text: no timestamps or jump links.")
    source: str
    message: str


class ExportResult(BaseModel):
    path: str = Field(description="Absolute path of the export on the machine running TubeKiroku.")
    format: Literal["markdown", "text"]
    layout: Literal["zip", "combined"]
    timestamps: bool
    videos_exported: int
    videos_missing: int = Field(description="Videos in scope without a transcript; listed in the manifest.")
    bytes: int
    message: str


class DeleteResult(BaseModel):
    status: Literal["preview", "deleted"]
    message: str
    videos: int
    versions: int
    segments: int
    channel: ChannelSummary | None = None
    cancelled_jobs: list[str] = []
