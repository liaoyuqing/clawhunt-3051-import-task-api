"""Runtime configuration resolved from environment variables only."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


@dataclass(frozen=True)
class Settings:
    """Settings read once at startup.

    ``database_url`` is only populated from the ``DATABASE_URL`` environment
    variable; it is never read from a checked-in file and never logged.
    """

    database_url: str | None = None
    pool_size: int = 5
    max_overflow: int = 5
    pool_pre_ping: bool = True
    api_prefix: str = "/api"
    openapi_tag: str = "imports"
    page_size_default: int = 20
    page_size_max: int = 100
    upload_max_bytes: int = 20 * 1024 * 1024
    parse_preview_rows: int = 200
    row_page_size_default: int = 50
    row_page_size_max: int = 200
    background_mode: str = field(default="threadpool")

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.environ.get("DATABASE_URL") or None,
            pool_size=_int_env("DB_POOL_SIZE", 5),
            max_overflow=_int_env("DB_MAX_OVERFLOW", 5),
            upload_max_bytes=_int_env("IMPORT_UPLOAD_MAX_BYTES", 20 * 1024 * 1024),
            parse_preview_rows=_int_env("IMPORT_PARSE_PREVIEW_ROWS", 200),
            background_mode=os.environ.get("IMPORT_BACKGROUND_MODE", "threadpool"),
        )

    def safe_summary(self) -> dict[str, object]:
        """Settings snapshot safe to log (never contains the connection string)."""
        return {
            "database_configured": self.database_url is not None,
            "pool_size": self.pool_size,
            "max_overflow": self.max_overflow,
            "upload_max_bytes": self.upload_max_bytes,
            "background_mode": self.background_mode,
        }


settings = Settings.from_env()
