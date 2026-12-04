"""Normalize YouTube links to canonical IDs and build citation URLs."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from tubekiroku.errors import TubeKirokuError

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = {"youtube.com", "youtube-nocookie.com"}
_PATH_PREFIXES = {"shorts", "embed", "live", "v", "e"}


def _strip_host(host: str) -> str:
    for prefix in ("www.", "m.", "music."):
        if host.startswith(prefix):
            return host[len(prefix) :]
    return host


def parse_video_id(value: str) -> str:
    """Return the 11-character video ID for a URL or bare ID.

    Accepts watch, youtu.be, Shorts, embed and live URLs. Tracking parameters and playlist IDs are
    ignored: a watch URL that also names a playlist still selects one video.
    """
    raw = (value or "").strip()
    if VIDEO_ID_RE.match(raw):
        return raw
    candidate: str | None = None
    url = raw if "://" in raw else f"https://{raw}"
    parts = urlsplit(url)
    host = _strip_host((parts.hostname or "").lower())
    segments = [s for s in parts.path.split("/") if s]
    if host == "youtu.be" and segments:
        candidate = segments[0]
    elif host in _YOUTUBE_HOSTS:
        if parts.path.rstrip("/") == "/watch":
            candidate = parse_qs(parts.query).get("v", [None])[0]
        elif len(segments) >= 2 and segments[0] in _PATH_PREFIXES:
            candidate = segments[1]
    if candidate and VIDEO_ID_RE.match(candidate):
        return candidate
    raise TubeKirokuError("invalid_input", f"Not a recognizable YouTube video URL or ID: {value!r}")


def watch_url(video_id: str, start_ms: int | None = None) -> str:
    url = f"https://www.youtube.com/watch?v={video_id}"
    if start_ms is not None:
        url += f"&t={max(start_ms, 0) // 1000}s"
    return url


CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
HANDLE_RE = re.compile(r"^@[A-Za-z0-9._\-\u00b7\u0080-\uffff]{3,100}$")


def channel_page_url(value: str) -> str:
    """Canonical page URL for a channel ID, @handle, or channel URL (/channel, /@, /c, /user)."""
    raw = (value or "").strip()
    if CHANNEL_ID_RE.match(raw):
        return f"https://www.youtube.com/channel/{raw}"
    if HANDLE_RE.match(raw):
        return f"https://www.youtube.com/{raw}"
    url = raw if "://" in raw else f"https://{raw}"
    parts = urlsplit(url)
    host = _strip_host((parts.hostname or "").lower())
    segments = [s for s in parts.path.split("/") if s]
    if host == "youtube.com" and segments:
        first = segments[0]
        if first.startswith("@") and HANDLE_RE.match(first):
            return f"https://www.youtube.com/{first}"
        if first == "channel" and len(segments) > 1 and CHANNEL_ID_RE.match(segments[1]):
            return f"https://www.youtube.com/channel/{segments[1]}"
        if first in ("c", "user") and len(segments) > 1:
            return f"https://www.youtube.com/{first}/{segments[1]}"
    raise TubeKirokuError("invalid_input", f"Not a recognizable YouTube channel URL, @handle or channel ID: {value!r}")


def uploads_playlist_id(channel_id: str) -> str:
    return "UU" + channel_id[2:]
