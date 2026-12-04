from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from tubekiroku.config import Settings
from tubekiroku.errors import TubeKirokuError
from tubekiroku.library import Library
from tubekiroku.sources.base import Cue, FetchedTrack, TrackInfo, VideoMetadata, select_track

VIDEO = "EXAMPLE0001"


def make_cues(n: int, step_ms: int = 4000, prefix: str = "line") -> list[Cue]:
    return [Cue(i * step_ms, i * step_ms + step_ms - 100, f"{prefix} {i}") for i in range(n)]


@dataclass
class FakeSource:
    name: str = "fake"
    tracks: dict[str, dict[TrackInfo, list[Cue]]] = field(default_factory=dict)
    metadata: dict[str, VideoMetadata] = field(default_factory=dict)
    fetch_calls: int = 0

    def add(self, video_id, cues, language="en", origin="creator", title="Deploying a sample service"):
        self.tracks.setdefault(video_id, {})[TrackInfo(language, language.upper(), origin)] = cues
        self.metadata[video_id] = VideoMetadata(title, "Example Channel", "https://www.youtube.com/@example")

    def list_tracks(self, video_id):
        if video_id not in self.tracks:
            raise TubeKirokuError("video_unavailable", "missing")
        return list(self.tracks[video_id])

    def fetch_transcript(self, video_id, language, origin):
        self.fetch_calls += 1
        info = select_track(self.list_tracks(video_id), language, origin)
        return FetchedTrack(info, list(self.tracks[video_id][info]), self.name)

    def fetch_metadata(self, video_id):
        return self.metadata.get(video_id)


@pytest.fixture
def source() -> FakeSource:
    src = FakeSource()
    src.add(VIDEO, make_cues(50))
    return src


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path)


@pytest.fixture
def library(settings, source) -> Library:
    return Library(settings.db_path, source)
