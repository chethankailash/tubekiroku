"""Wires settings, sources and services together. Tests build an App with fake sources."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from tubekiroku.channels import Channels
from tubekiroku.clock import Clock, utcnow
from tubekiroku.config import Settings
from tubekiroku.exports import Exporter
from tubekiroku.jobs import JobConfig, Jobs
from tubekiroku.library import Library
from tubekiroku.manage import Manager
from tubekiroku.search import Search
from tubekiroku.sources.base import ChannelSource, TranscriptSource


@dataclass
class App:
    settings: Settings
    library: Library
    channels: Channels
    jobs: Jobs
    search: Search
    manager: Manager
    exporter: Exporter

    @classmethod
    def build(
        cls,
        settings: Settings,
        transcript_source: TranscriptSource | None = None,
        channel_source: ChannelSource | None = None,
        clock: Clock = utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ) -> App:
        if transcript_source is None:
            from tubekiroku.sources.youtube import YouTubeSource

            transcript_source = YouTubeSource(proxy_url=settings.proxy_url)
        if channel_source is None:
            from tubekiroku.sources.channels import YouTubeChannelSource

            channel_source = YouTubeChannelSource(proxy_url=settings.proxy_url)
        library = Library(settings.db_path, transcript_source)
        channels = Channels(settings.db_path, channel_source, clock)
        config = JobConfig(fetch_delay_s=settings.fetch_delay_s, max_import=settings.max_import)
        jobs = Jobs(settings.db_path, library, channels, channel_source, config, clock, sleep)
        settings.import_dir.mkdir(parents=True, exist_ok=True)
        return cls(
            settings,
            library,
            channels,
            jobs,
            Search(settings.db_path, channels),
            Manager(settings.db_path, library, channels, settings.import_dir, clock),
            Exporter(settings.db_path, settings.export_dir, channels, clock),
        )
