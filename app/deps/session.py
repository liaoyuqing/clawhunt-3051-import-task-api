"""FastAPI dependencies exposing the database and runtime services."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.db import Database


def get_database(request: Request) -> Database:
    return request.app.state.db


def get_session(request: Request) -> Iterator[Session]:
    """Open one unit of work per request.

    Mutating handlers serialise on the batch row with ``SELECT ... FOR UPDATE``,
    so two concurrent transitions cannot overwrite each other. The lock is only
    taken by handlers that mutate; read handlers never wait on it. Foreign keys
    are checked with a separate ``SELECT ... FOR KEY SHARE`` instead of a hidden
    lock, so an insert never deadlocks against a concurrent row update.
    """
    database: Database = request.app.state.db
    session = database.session_factory()
    session.info["comments"] = {}
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_services(request: Request) -> Any:
    return request.app.state.services


def get_progress_tracker(request: Request) -> Any:
    return request.app.state.progress
