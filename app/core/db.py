"""SQLAlchemy engine/session plumbing.

The connection string is taken exclusively from the ``DATABASE_URL``
environment variable. Tests point it at an isolated schema via the
``search_path`` option and drop that schema when the test session ends.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, settings as default_settings


def create_db_engine(settings: Settings | None = None) -> Engine:
    """Build a pool-configured engine; raises if no connection string is configured."""
    cfg = settings or default_settings
    if not cfg.database_url:
        raise RuntimeError(
            "DATABASE_URL is not configured. Export it in the environment before starting the service."
        )
    return create_engine(
        cfg.database_url,
        pool_size=cfg.pool_size,
        max_overflow=cfg.max_overflow,
        pool_pre_ping=cfg.pool_pre_ping,
        future=True,
    )


class Database:
    """Thin holder bundling an engine with its session factory."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        self.engine.dispose()
