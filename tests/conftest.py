from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from tubekiroku.app import App
from tubekiroku.config import Settings
from tubekiroku.errors import TubeKirokuError
from tubekiroku.sources.base import (
    ChannelEntry,
    ChannelMeta,
    Cue,
    FetchedTrack,
    TrackInfo,
    UploadListing,
    VideoMetadata,
    select_track,
)

VIDEO = "EXAMPLE0001"
CHANNEL_ID = "UC" + "x" * 22


def make_cues(n: int, step_ms: int = 4000, prefix: str = "line") -> list[Cue]:
    return [Cue(i * step_ms, i * step_ms + step_ms - 100, f"{prefix} {i}") for i in range(n)]


@dataclass
class FakeSource:
    name: str = "fake"
    tracks: dict[str, dict[TrackInfo, list[Cue]]] = field(default_factory=dict)
    metadata: dict[str, VideoMetadata] = field(default_factory=dict)
    failures: dict[str, list[TubeKirokuError]] = field(default_factory=dict)
    fetched: list[str] = field(default_factory=list)

    @property
    def fetch_calls(self) -> int:
        return len(self.fetched)

    def add(self, video_id, cues, language="en", origin="creator", title="Deploying a sample service"):
        self.tracks.setdefault(video_id, {})[TrackInfo(language, language.upper(), origin)] = cues
        self.metadata[video_id] = VideoMetadata(title, "Example Channel", "https://www.youtube.com/@example")

    def fail(self, video_id, *errors: TubeKirokuError):
        self.failures.setdefault(video_id, []).extend(errors)

    def list_tracks(self, video_id):
        if video_id not in self.tracks:
            raise TubeKirokuError("no_captions", "No captions found.")
        return list(self.tracks[video_id])

    def fetch_transcript(self, video_id, language, origin):
        self.fetched.append(video_id)
        if self.failures.get(video_id):
            raise self.failures[video_id].pop(0)
        info = select_track(self.list_tracks(video_id), language, origin)
        return FetchedTrack(info, list(self.tracks[video_id][info]), self.name)

    def fetch_metadata(self, video_id):
        return self.metadata.get(video_id)


@dataclass
class FakeChannelSource:
    channels: dict[str, ChannelMeta] = field(default_factory=dict)
    uploads: dict[str, list[ChannelEntry]] = field(default_factory=dict)
    break_after: int | None = None  # simulate an interrupted listing once
    resolve_calls: int = 0

    def add(self, channel_id, title, handle, video_ids):
        self.channels[channel_id] = ChannelMeta(
            channel_id, title, handle, f"https://www.youtube.com/channel/{channel_id}"
        )
        self.uploads[channel_id] = [ChannelEntry(v, f"Video {v}", 600) for v in video_ids]

    def resolve_channel(self, page_url):
        self.resolve_calls += 1
        tail = page_url.rsplit("/", 1)[-1]
        for meta in self.channels.values():
            if tail in (meta.channel_id, meta.handle):
                return meta
        raise TubeKirokuError("not_found", f"No YouTube channel at {page_url}.")

    def list_uploads(self, channel_id):
        entries = list(self.uploads[channel_id])
        limit, self.break_after = self.break_after, None

        def gen():
            for i, e in enumerate(entries):
                if limit is not None and i == limit:
                    raise TubeKirokuError("upstream_error", "Listing stopped early", retryable=True)
                yield e

        return UploadListing(count=len(entries), entries=gen())


class FakeClock:
    def __init__(self):
        self.now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.now

    def advance(self, seconds: float):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def source() -> FakeSource:
    src = FakeSource()
    src.add(VIDEO, make_cues(50))
    return src


@pytest.fixture
def channel_source() -> FakeChannelSource:
    return FakeChannelSource()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path)


@pytest.fixture
def app(settings, source, channel_source, clock) -> App:
    return App.build(settings, source, channel_source, clock=clock, sleep=lambda s: None)


@pytest.fixture
def library(app):
    return app.library
