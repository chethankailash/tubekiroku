"""Fetch caption tracks from YouTube via youtube-transcript-api, from the user's own connection."""

from __future__ import annotations

import requests
import youtube_transcript_api as yta
from youtube_transcript_api.proxies import GenericProxyConfig

from tubekiroku.errors import TubeKirokuError
from tubekiroku.sources.base import Cue, FetchedTrack, Origin, TrackInfo, VideoMetadata, select_track
from tubekiroku.urls import watch_url

OEMBED_URL = "https://www.youtube.com/oembed"


def _map_error(exc: Exception, video_id: str) -> TubeKirokuError:
    if isinstance(exc, yta.TranscriptsDisabled):
        return TubeKirokuError("no_captions", f"Captions are disabled for video {video_id}.")
    if isinstance(exc, yta.NoTranscriptFound):
        return TubeKirokuError("language_unavailable", f"No caption track in the requested language for {video_id}.")
    if isinstance(exc, (yta.VideoUnavailable, yta.VideoUnplayable, yta.InvalidVideoId, yta.AgeRestricted)):
        return TubeKirokuError("video_unavailable", f"Video {video_id} is unavailable: {type(exc).__name__}.")
    if isinstance(exc, (yta.IpBlocked, yta.RequestBlocked)):
        return TubeKirokuError(
            "blocked",
            "YouTube is blocking requests from this network. Try again later, or set TUBEKIROKU_PROXY_URL.",
            retryable=True,
        )
    if isinstance(exc, requests.RequestException):
        return TubeKirokuError("network_error", f"Network error contacting YouTube: {exc}", retryable=True)
    return TubeKirokuError(
        "upstream_error", f"YouTube returned an unexpected response: {type(exc).__name__}.", retryable=True
    )


class YouTubeSource:
    name = "youtube"

    def __init__(self, proxy_url: str | None = None, timeout: float = 20.0) -> None:
        self._proxy_url = proxy_url
        self._timeout = timeout

    def _api(self) -> yta.YouTubeTranscriptApi:
        # A new client per call: YouTubeTranscriptApi is not thread-safe and tools run in worker threads.
        proxy = GenericProxyConfig(http_url=self._proxy_url, https_url=self._proxy_url) if self._proxy_url else None
        return yta.YouTubeTranscriptApi(proxy_config=proxy)

    @staticmethod
    def _info(t: yta.Transcript) -> TrackInfo:
        # Auto-dubbed tracks are marked variant=timing-optimized in the caption URL; the spoken one is not.
        dubbed = t.is_generated and "variant=timing-optimized" in getattr(t, "_url", "")
        return TrackInfo(t.language_code, t.language, "auto" if t.is_generated else "creator", dubbed)

    def _list(self, video_id: str) -> list[yta.Transcript]:
        try:
            return list(self._api().list(video_id))
        except Exception as exc:  # noqa: BLE001 - mapped to stable codes
            raise _map_error(exc, video_id) from exc

    def list_tracks(self, video_id: str) -> list[TrackInfo]:
        return [self._info(t) for t in self._list(video_id)]

    def fetch_transcript(self, video_id: str, language: str | None, origin: Origin | None) -> FetchedTrack:
        transcripts = self._list(video_id)
        chosen = select_track([self._info(t) for t in transcripts], language, origin)
        transcript = next(t for t in transcripts if self._info(t) == chosen)
        try:
            fetched = transcript.fetch()
        except Exception as exc:  # noqa: BLE001
            raise _map_error(exc, video_id) from exc
        cues = [
            Cue(round(s.start * 1000), round((s.start + s.duration) * 1000), s.text)
            for s in fetched.snippets
            if s.text.strip()
        ]
        return FetchedTrack(info=chosen, cues=cues, source=self.name)

    def fetch_metadata(self, video_id: str) -> VideoMetadata | None:
        """Title and channel from the public oEmbed endpoint; None if the video is private or removed."""
        try:
            resp = requests.get(
                OEMBED_URL,
                params={"url": watch_url(video_id), "format": "json"},
                timeout=self._timeout,
                proxies={"http": self._proxy_url, "https": self._proxy_url} if self._proxy_url else None,
            )
        except requests.RequestException:
            return None
        if resp.status_code != 200:
            return None
        data = resp.json()
        return VideoMetadata(data.get("title"), data.get("author_name"), data.get("author_url"))
