"""Test harness: isolated PostgreSQL schema, seeded fixtures and an ASGI client.

The suite runs against the real PostgreSQL 16 server addressed by
``TEST_DATABASE_URL`` (falling back to ``DATABASE_URL``). Every session gets
its own throw-away schema selected through ``search_path``; the schema is
dropped at the end of the session and ``public`` is never touched.
"""

from __future__ import annotations

import io
import os
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url

from app.core.db import Database
from app.main import create_app
from app.models import Base

ROOT = Path(__file__).resolve().parents[1]
TEST_SCHEMA = f"imports_{uuid.uuid4().hex[:10]}"


def _database_url() -> URL:
    raw = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not raw:
        pytest.exit(
            "TEST_DATABASE_URL (or DATABASE_URL) must point at a PostgreSQL instance before running the suite.",
            returncode=2,
        )
    return make_url(raw)


@pytest.fixture(scope="session")
def engine() -> Iterator[object]:
    base_url = _database_url()
    admin = create_engine(base_url, isolation_level="AUTOCOMMIT", future=True)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA "{TEST_SCHEMA}"'))
    scoped_url = base_url.update_query_dict({"options": f"-csearch_path={TEST_SCHEMA}"})
    scoped = create_engine(scoped_url, future=True)
    try:
        Base.metadata.create_all(bind=scoped, checkfirst=True)
        yield scoped
    finally:
        scoped.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{TEST_SCHEMA}" CASCADE'))
        admin.dispose()


@pytest.fixture(autouse=True)
def clean_target_records(engine) -> Iterator[None]:
    """Every test starts from an empty target table.

    The import tests share one schema, so records created by an earlier commit
    would otherwise turn the next file into updates instead of creates and the
    create/rollback counts would depend on test order.
    """
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE TABLE import_target_records"))
    yield


@pytest.fixture(scope="session")
def database(engine) -> Iterator[Database]:
    db = Database(engine)
    yield db
    db.dispose()


@pytest.fixture(scope="session")
def storage_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("import-storage")


@pytest.fixture(scope="module")
def app_factory_module(database: Database, storage_root: Path):
    """Module-scoped builder for suites that only need one application instance."""

    def _build():
        from app.core.config import Settings

        settings = Settings(
            database_url=str(database.engine.url.render_as_string(hide_password=True)),
            background_mode="inline",
            parse_preview_rows=500,
        )
        return create_app(settings, database=database, storage_root=storage_root)

    return _build


@pytest.fixture()
def app_factory(database: Database, storage_root: Path):
    """Build the application with the inline task runner and the test schema."""
    from app.core.config import Settings

    def _build():
        settings = Settings(
            database_url=str(database.engine.url.render_as_string(hide_password=True)),
            background_mode="inline",
            parse_preview_rows=500,
        )
        return create_app(settings, database=database, storage_root=storage_root)

    return _build


@pytest.fixture()
def client(app_factory) -> Iterator[httpx.Client]:
    from fastapi.testclient import TestClient

    app = app_factory()
    http = TestClient(app, base_url="http://imports.test")
    try:
        yield http
    finally:
        http.close()


def _xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, rows in sheets.items():
        worksheet = workbook.create_sheet(name)
        for row in rows:
            worksheet.append(list(row))
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


COMPANY_HEADERS = [
    "Enterprise code",
    "Enterprise name",
    "Industry",
    "Region",
    "Room number",
    "Member level",
    "Contact",
    "Phone",
    "Start date",
    "End date",
    "Annual fee",
]


def company_rows() -> list[list[object]]:
    """Eight fictional member companies: creates, a warning, a duplicate and errors."""
    return [
        COMPANY_HEADERS,
        ["MB-1001", "Aurora Sample Works", "Manufacturing", "North Harbour", "A-101", "gold", "Lin Sample", "13800000001", date(2026, 1, 1), date(2026, 12, 31), 128000],
        ["MB-1002", "Blue Ridge Sample Foods", "Food", "East Gate", "A-102", "silver", "Wu Sample", "13800000002", date(2026, 2, 1), date(2026, 12, 31), 96000],
        ["MB-1003", "Cobalt Sample Robotics", "Robotics", "West Yard", "B-201", "gold", "Zhao Sample", "13800000003", date(2026, 3, 1), date(2026, 12, 31), 150000],
        ["MB-1004", "Delta Sample Logistics", "Logistics", "South Dock", "B-202", "silver", "Sun Sample", "13800000004", date(2026, 3, 15), date(2026, 12, 31), 88000],
        ["", "Echo Sample Studio", "Design", "North Harbour", "C-301", "bronze", "Qian Sample", "13800000005", date(2026, 4, 1), date(2026, 11, 30), 42000],
        ["MB-1006", "", "Legal", "East Gate", "C-302", "gold", "Zhou Sample", "13800000006", date(2026, 4, 10), date(2026, 12, 31), 72000],
        ["MB-1001", "Aurora Sample Works", "Manufacturing", "North Harbour", "A-101", "gold", "Lin Sample", "13800000001", date(2026, 1, 1), date(2026, 12, 31), 128000],
        ["MB-1007", "Foxtrot Sample Energy", "Energy", "South Dock", "D-401", "platinum", "", "12345", date(2026, 5, 1), date(2026, 12, 31), 240000],
    ]


def build_company_workbook() -> bytes:
    return _xlsx(
        {
            "Notes": [["Internal note"], ["Fictional workbook used by the import tests"]],
            "Members": company_rows(),
        }
    )


def build_csv(rows: list[list[object]]) -> bytes:
    buffer = io.StringIO()
    for row in rows:
        buffer.write(",".join("" if cell is None else str(cell) for cell in row) + "\r\n")
    return buffer.getvalue().encode("utf-8-sig")


@pytest.fixture()
def company_workbook() -> bytes:
    return build_company_workbook()


@pytest.fixture()
def site_id() -> str:
    from app.deps.identity import STUB_SITE_ID

    return str(STUB_SITE_ID)


def upload(client: httpx.Client, workbook: bytes, *, site_id: str, source_type: str = "member_company", name: str = "members.xlsx") -> dict:
    response = client.post(
        "/api/imports",
        files={"file": (name, workbook, "application/octet-stream")},
        data={"source_type": source_type, "site_id": site_id},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture()
def created_batch(client: httpx.Client, company_workbook: bytes, site_id: str) -> dict:
    return upload(client, company_workbook, site_id=site_id)


__all__ = ["TEST_SCHEMA", "build_company_workbook", "company_rows", "build_csv", "upload", "COMPANY_HEADERS"]
