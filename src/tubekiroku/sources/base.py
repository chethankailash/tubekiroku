"""Source-neutral types and track selection rules."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal, Protocol

from tubekiroku.errors import TubeKirokuError

Origin = Literal["creator", "auto", "file", "unknown"]


@dataclass(frozen=True)
class TrackInfo:
    language_code: str
    language_name: str | None
    origin: Origin
    dubbed: bool = False  # YouTube's automatic dub of another language, not what was spoken


@dataclass(frozen=True)
class Cue:
    start_ms: int | None
    end_ms: int | None
    text: str


@dataclass(frozen=True)
class FetchedTrack:
    info: TrackInfo
    cues: list[Cue]
    source: str


@dataclass(frozen=True)
class VideoMetadata:
    title: str | None
    channel_name: str | None
    channel_url: str | None


@dataclass(frozen=True)
class ChannelMeta:
    channel_id: str
    title: str | None
    handle: str | None
    url: str


@dataclass(frozen=True)
class ChannelEntry:
    video_id: str
    title: str | None
    duration_s: int | None


@dataclass
class UploadListing:
    """Uploads newest first. `entries` is lazy: pages are fetched as it is consumed."""

    count: int | None
    entries: Iterator[ChannelEntry]


class ChannelSource(Protocol):
    def resolve_channel(self, page_url: str) -> ChannelMeta: ...

    def list_uploads(self, channel_id: str) -> UploadListing: ...


class TranscriptSource(Protocol):
    name: str

    def list_tracks(self, video_id: str) -> list[TrackInfo]: ...

    def fetch_transcript(self, video_id: str, language: str | None, origin: Origin | None) -> FetchedTrack: ...

    def fetch_metadata(self, video_id: str) -> VideoMetadata | None: ...


def _lang_matches(code: str, wanted: str) -> bool:
    code, wanted = code.lower(), wanted.lower()
    return code == wanted or code.split("-")[0] == wanted


def select_track(tracks: list[TrackInfo], language: str | None, origin: Origin | None = None) -> TrackInfo:
    """Pick a track: honor the requested language, prefer creator captions over automatic ones.

    With no language requested, the language of the original (non-dubbed) automatic track is taken as
    the spoken language. Videos with auto-dubbing have one automatic track per dubbed language.
    """
    candidates = [t for t in tracks if origin is None or t.origin == origin]
    if language:
        exact = [t for t in candidates if t.language_code.lower() == language.lower()]
        matching = exact or [t for t in candidates if _lang_matches(t.language_code, language)]
    else:
        auto = [t for t in tracks if t.origin == "auto"]
        spoken = [t.language_code for t in sorted(auto, key=lambda t: t.dubbed)]
        matching = [t for t in candidates if spoken and _lang_matches(t.language_code, spoken[0])] or [
            t for t in candidates if _lang_matches(t.language_code, "en")
        ]
        matching = matching or candidates
    if not matching:
        raise TubeKirokuError(
            "language_unavailable" if tracks else "no_captions",
            f"No {origin + ' ' if origin else ''}captions in {language!r}." if tracks else "No captions found.",
            available=[{"language": t.language_code, "origin": t.origin} for t in tracks],
        )
    rank = {"creator": 0, "file": 1, "auto": 2, "unknown": 3}
    return sorted(matching, key=lambda t: (rank[t.origin], t.dubbed))[0]
