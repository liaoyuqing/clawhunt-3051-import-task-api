"""Application factory for the import task module.

The module ships as a standalone FastAPI application (``app.main:create_app``)
that the platform host mounts under ``/api``. Every route lives under the
``/api/imports`` prefix and is tagged ``imports`` in the OpenAPI document.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes import imports as imports_routes
from app.core.config import Settings, settings as default_settings
from app.core.db import Database, create_db_engine
from app.core.errors import ApiError, ErrorBody, ValidationFailedError
from app.core.progress import ProgressTracker
from app.models import Base
from app.services.background import build_runner
from app.services.import_service import ImportService

logger = logging.getLogger("app.imports")

APP_TITLE = "Member space platform - import tasks"
APP_VERSION = "1.0.0"
DEFAULT_STORAGE_ROOT = Path("var") / "imports"


def _error_response(status_code: int, code: str, message: str, detail: dict[str, Any]) -> JSONResponse:
    body = ErrorBody(code=code, message=message, detail=detail)
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


def _reason_phrase(status_code: int) -> str:
    phrases = {400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict", 429: "Too Many Requests"}
    return phrases.get(status_code, "Request failed")


def _install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return _error_response(exc.status_code, exc.code, exc.message, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
            for error in exc.errors()
        ]
        return _error_response(422, "VALIDATION_ERROR", "The request payload is invalid.", {"errors": errors})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict) and "code" in detail:
            return _error_response(
                exc.status_code,
                str(detail.get("code")),
                str(detail.get("message", "")),
                dict(detail.get("detail") or {}),
            )
        return _error_response(
            exc.status_code,
            "HTTP_ERROR",
            str(detail) if detail else _reason_phrase(exc.status_code),
            {"status_code": exc.status_code},
        )

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:  # pragma: no cover - last resort
        logger.exception("Unhandled error in imports API: %s", type(exc).__name__)
        return _error_response(500, "INTERNAL_ERROR", "Unexpected server error.", {"error_type": type(exc).__name__})


def create_app(settings: Settings | None = None, *, database: Database | None = None, storage_root: Path | None = None) -> FastAPI:
    """Build the FastAPI application.

    ``settings`` and ``database`` can be injected by tests; by default the
    connection string comes from ``DATABASE_URL``.
    """
    cfg = settings or default_settings
    if database is None:
        database = Database(create_db_engine(cfg))
    store = Path(storage_root) if storage_root is not None else DEFAULT_STORAGE_ROOT
    store.mkdir(parents=True, exist_ok=True)
    progress = ProgressTracker()
    runner = build_runner(cfg.background_mode)
    services = ImportService(
        database.session_factory,
        store,
        progress,
        runner,
        parse_preview_rows=cfg.parse_preview_rows,
        upload_max_bytes=cfg.upload_max_bytes,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        logger.info("imports api started: %s", cfg.safe_summary())
        try:
            yield
        finally:
            runner.shutdown()
            database.dispose()

    app = FastAPI(
        title=APP_TITLE,
        version=APP_VERSION,
        description=(
            "REST interface of the historical data import tasks: upload, mapping confirmation, "
            "dry-run, commit, rollback and report download. Errors use the {code, message, detail} envelope."
        ),
        lifespan=lifespan,
        openapi_tags=[
            {"name": "imports", "description": "Historical data cleaning and import tasks."},
        ],
    )
    app.state.db = database
    app.state.services = services
    app.state.progress = progress
    app.state.settings = cfg
    _install_exception_handlers(app)
    app.include_router(imports_routes.router, prefix=cfg.api_prefix)

    @app.get("/healthz", include_in_schema=False)
    async def _health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def ensure_schema(engine) -> None:
    """Create the module tables when missing (idempotent, safe to re-run)."""
    Base.metadata.create_all(bind=engine, checkfirst=True)


__all__ = ["create_app", "ensure_schema", "Base", "ValidationFailedError"]
