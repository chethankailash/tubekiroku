"""Opaque continuation cursors: URL-safe base64 of compact JSON."""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any

from tubekiroku.errors import TubeKirokuError


def encode(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(cursor: str, required: tuple[str, ...]) -> dict[str, Any]:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (binascii.Error, ValueError) as exc:
        raise TubeKirokuError("cursor_invalid", "Cursor is malformed. Restart without a cursor.") from exc
    if not isinstance(data, dict) or any(k not in data for k in required):
        raise TubeKirokuError("cursor_invalid", "Cursor does not belong to this tool. Restart without a cursor.")
    return data
