"""Runtime settings, read from environment variables."""

from __future__ import annotations

import os
import secrets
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

    import_dir_override: Path | None = None
    export_dir_override: Path | None = None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "library.sqlite3"

    def connector_secret(self) -> str:
        """Secret for the public MCP endpoint: TUBEKIROKU_SECRET, or generated once and kept in the data dir."""
        if env := os.environ.get("TUBEKIROKU_SECRET"):
            return env
        path = self.data_dir / "connector-secret"
        if not path.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(24))
        return path.read_text().strip()

    @property
    def import_dir(self) -> Path:
        return self.import_dir_override or self.data_dir / "inbox"

    @property
    def export_dir(self) -> Path:
        return self.export_dir_override or self.data_dir / "exports"

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            data_dir=default_data_dir(),
            proxy_url=os.environ.get("TUBEKIROKU_PROXY_URL") or None,
            fetch_delay_s=float(os.environ.get("TUBEKIROKU_FETCH_DELAY", "1.5")),
            max_import=int(os.environ.get("TUBEKIROKU_MAX_IMPORT", "1000")),
            import_dir_override=Path(v) if (v := os.environ.get("TUBEKIROKU_IMPORT_DIR")) else None,
            export_dir_override=Path(v) if (v := os.environ.get("TUBEKIROKU_EXPORT_DIR")) else None,
        )
