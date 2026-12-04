"""Error type with stable, client-facing codes (see proposal p.11)."""

from __future__ import annotations

import json
from typing import Any


class TubeKirokuError(Exception):
    """A failure the assistant can explain or act on.

    Codes: invalid_input, not_found, no_captions, language_unavailable, video_unavailable,
    empty_track, blocked, upstream_error, network_error, cursor_invalid.
    """

    def __init__(self, code: str, message: str, *, retryable: bool = False, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details

    def to_payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "retryable": self.retryable, **self.details}

    def to_json(self) -> str:
        return json.dumps(self.to_payload(), ensure_ascii=False)
