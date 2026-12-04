"""Runtime settings, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def default_data_dir() -> Path:
    if env := os.environ.get("TUBEKIROKU_DATA_DIR"):
        return Path(env)
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "tubekiroku"


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    proxy_url: str | None = None
    fetch_delay_s: float = 1.5
    max_import: int = 1000

    @property
    def db_path(self) -> Path:
        return self.data_dir / "library.sqlite3"

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            data_dir=default_data_dir(),
            proxy_url=os.environ.get("TUBEKIROKU_PROXY_URL") or None,
            fetch_delay_s=float(os.environ.get("TUBEKIROKU_FETCH_DELAY", "1.5")),
            max_import=int(os.environ.get("TUBEKIROKU_MAX_IMPORT", "1000")),
        )
