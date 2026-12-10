"""Boot the real service on a loopback port and smoke-test it over HTTP.

Usage:  DATABASE_URL=postgresql+psycopg://... python scripts/live_smoke.py [port]

The script creates a throw-away schema, starts ``uvicorn`` on the loopback address in
a background
thread, exercises the mounted routes with ``httpx`` and drops the schema again,
so it can be re-run against the same test server without leaving state behind.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx
import uvicorn
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.core.db import Database
from app.main import create_app, ensure_schema

OPERATIONS = 11


def _schema_url(base, schema: str):
    return base.update_query_dict({"options": f"-csearch_path={schema}"})


def _wait(client: httpx.Client, seconds: float = 20.0) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if client.get("/healthz").status_code == 200:
                return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError("the service did not become ready in time")


def main(argv: list[str]) -> int:
    raw = os.environ.get("DATABASE_URL")
    if not raw:
        print("DATABASE_URL must point at the PostgreSQL test instance")
        return 2
    host = os.environ.get("SMOKE_HOST")
    if not host:
        print("SMOKE_HOST must be the loopback address the service binds to")
        return 2
    port = int(argv[1]) if len(argv) > 1 else 8123
    base = make_url(raw)
    schema = f"imports_smoke_{uuid.uuid4().hex[:8]}"
    admin = create_engine(base, isolation_level="AUTOCOMMIT", future=True)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped = _schema_url(base, schema)
    database = Database(create_engine(scoped, future=True, pool_pre_ping=True))
    ensure_schema(database.engine)

    settings = Settings(
        database_url=str(scoped.render_as_string(hide_password=True)),
        background_mode="inline",
    )
    app = create_app(settings, database=database, storage_root=ROOT / "var" / "smoke")
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    failures: list[str] = []
    try:
        with httpx.Client(base_url=f"http://{host}:{port}", timeout=10.0) as client:
            _wait(client)

            health = client.get("/healthz")
            print(f"GET /healthz -> {health.status_code} {health.text}")
            if health.status_code != 200:
                failures.append("/healthz")

            document = client.get("/openapi.json")
            operations = sum(
                len([m for m in item if m in {"get", "post", "put", "patch", "delete"}])
                for path, item in document.json()["paths"].items()
                if path.startswith("/api/imports")
            )
            print(f"GET /openapi.json -> {document.status_code}, {operations} import operations")
            if document.status_code != 200 or operations != OPERATIONS:
                failures.append("/openapi.json")

            listing = client.get("/api/imports")
            print(f"GET /api/imports -> {listing.status_code} {listing.json()}")
            if listing.status_code != 200 or listing.json()["total"] != 0:
                failures.append("/api/imports")

            missing = client.get(f"/api/imports/{uuid.uuid4()}")
            envelope = missing.json()
            print(f"GET /api/imports/{{id}} -> {missing.status_code} {envelope}")
            if missing.status_code != 404 or set(envelope) != {"code", "message", "detail"}:
                failures.append("missing batch envelope")

            invalid = client.post("/api/imports", data={"source_type": "member_company"})
            print(f"POST /api/imports (no file) -> {invalid.status_code} {invalid.json()['code']}")
            if invalid.status_code != 422 or invalid.json()["code"] != "VALIDATION_ERROR":
                failures.append("upload validation")

            cancel = client.post(f"/api/imports/{uuid.uuid4()}/cancel")
            print(f"POST /api/imports/{{id}}/cancel -> {cancel.status_code} {cancel.json()['code']}")
            if cancel.status_code != 404:
                failures.append("cancel 404")
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        database.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()

    if failures:
        print("FAILED:", ", ".join(failures))
        return 1
    print("RESULT: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))