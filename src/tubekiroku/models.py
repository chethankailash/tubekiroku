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
