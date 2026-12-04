"""Discover a channel's identity and uploads: one page request plus yt-dlp's flat playlist listing."""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Iterator
from typing import Any

import requests
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from tubekiroku.errors import TubeKirokuError
from tubekiroku.sources.base import ChannelEntry, ChannelMeta, UploadListing
from tubekiroku.urls import CHANNEL_ID_RE, VIDEO_ID_RE, uploads_playlist_id

log = logging.getLogger(__name__)

_CANONICAL = re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"')
_EXTERNAL_ID = re.compile(r'"externalId":"(UC[\w-]{22})"')
_OG_TITLE = re.compile(r'<meta property="og:title" content="([^"]*)"')
_VANITY = re.compile(r'"vanityChannelUrl":"https?://www\.youtube\.com/(@[^"]+)"')
_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)", "Accept-Language": "en-US,en;q=0.9"}


class _YtDlpLogger:
    """yt-dlp must never write to stdout: on the stdio transport that would corrupt the MCP stream."""

    def debug(self, msg: str) -> None:
        log.debug(msg)

    def info(self, msg: str) -> None:
        log.debug(msg)

    def warning(self, msg: str) -> None:
        log.info(msg)

    def error(self, msg: str) -> None:
        log.warning(msg)


class YouTubeChannelSource:
    def __init__(self, proxy_url: str | None = None, timeout: float = 20.0) -> None:
        self._proxy_url = proxy_url
        self._timeout = timeout

    def _ydl(self) -> YoutubeDL:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "skip_download": True,
            "extract_flat": "in_playlist",
            "lazy_playlist": True,
            "logger": _YtDlpLogger(),
            "socket_timeout": self._timeout,
        }
        if self._proxy_url:
            opts["proxy"] = self._proxy_url
        return YoutubeDL(opts)

    def resolve_channel(self, page_url: str) -> ChannelMeta:
        proxies = {"http": self._proxy_url, "https": self._proxy_url} if self._proxy_url else None
        try:
            resp = requests.get(
                page_url, headers=_HEADERS, cookies={"SOCS": "CAI"}, timeout=self._timeout, proxies=proxies
            )
        except requests.RequestException as exc:
            raise TubeKirokuError("network_error", f"Network error contacting YouTube: {exc}", retryable=True) from exc
        if resp.status_code == 404:
            raise TubeKirokuError("not_found", f"No YouTube channel at {page_url}.")
        if resp.status_code == 429:
            raise TubeKirokuError("blocked", "YouTube is rate-limiting this network. Try again later.", retryable=True)
        page = resp.text if resp.ok else ""
        match = _CANONICAL.search(page) or _EXTERNAL_ID.search(page)
        if match:
            title = _OG_TITLE.search(page)
            vanity = _VANITY.search(page)
            return ChannelMeta(
                channel_id=match.group(1),
                title=html.unescape(title.group(1)) if title else None,
                handle=vanity.group(1) if vanity else None,
                url=f"https://www.youtube.com/channel/{match.group(1)}",
            )
        log.info("Channel page did not parse; falling back to yt-dlp for %s", page_url)
        return self._resolve_with_ytdlp(page_url)

    def _resolve_with_ytdlp(self, page_url: str) -> ChannelMeta:
        try:
            with self._ydl() as ydl:
                info = ydl.extract_info(page_url, download=False, process=False)
        except DownloadError as exc:
            raise TubeKirokuError("not_found", f"Could not resolve channel {page_url}: {exc}") from exc
        channel_id = info.get("channel_id") or info.get("id")
        if not channel_id or not CHANNEL_ID_RE.match(channel_id):
            raise TubeKirokuError("not_found", f"Could not resolve channel {page_url}.")
        handle = info.get("uploader_id")
        return ChannelMeta(
            channel_id=channel_id,
            title=info.get("channel") or info.get("title"),
            handle=handle if handle and handle.startswith("@") else None,
            url=f"https://www.youtube.com/channel/{channel_id}",
        )

    def list_uploads(self, channel_id: str) -> UploadListing:
        url = f"https://www.youtube.com/playlist?list={uploads_playlist_id(channel_id)}"
        ydl = self._ydl()
        try:
            info = ydl.extract_info(url, download=False, process=False)
        except DownloadError as exc:
            ydl.close()
            message = str(exc)
            if "does not exist" in message or "unavailable" in message.lower():
                raise TubeKirokuError("not_found", f"Channel {channel_id} has no public uploads.") from exc
            raise TubeKirokuError("upstream_error", f"Could not list uploads: {message}", retryable=True) from exc

        def entries() -> Iterator[ChannelEntry]:
            try:
                for entry in info.get("entries") or []:
                    video_id = (entry or {}).get("id")
                    if not video_id or not VIDEO_ID_RE.match(video_id):
                        continue
                    duration = entry.get("duration")
                    yield ChannelEntry(video_id, entry.get("title"), int(duration) if duration else None)
            except DownloadError as exc:
                raise TubeKirokuError("upstream_error", f"Listing stopped early: {exc}", retryable=True) from exc
            finally:
                ydl.close()

        return UploadListing(count=info.get("playlist_count"), entries=entries())
