"""Export the OpenAPI document through the mounted application (httpx ASGI transport).

Unlike ``export_openapi.py`` this script boots the real application factory with
the settings from the environment, so the JSON it writes is exactly what
``GET /openapi.json`` serves. No database connection is opened while rendering.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx
from sqlalchemy import create_engine

from app.core.config import Settings
from app.core.db import Database
from app.main import create_app


def main(argv: list[str]) -> int:
    output = Path(argv[1]) if len(argv) > 1 else ROOT / "docs" / "api" / "openapi.json"
    settings = Settings(database_url="sqlite+pysqlite:///:memory:", background_mode="inline")
    engine = create_engine("sqlite+pysqlite:///:memory:")
    app = create_app(settings, database=Database(engine), storage_root=ROOT / "var" / "imports")
    with httpx.Client(transport=httpx.ASGITransport(app=app), base_url="http://imports.internal") as client:
        response = client.get("/openapi.json")
    response.raise_for_status()
    document = response.json()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(document, indent=2, ensure_ascii=False), encoding="utf-8")
    operations = sum(
        1
        for path, item in document["paths"].items()
        if path.startswith("/api/imports")
        for method in item
        if method.lower() in {"get", "post", "put", "patch", "delete"}
    )
    print(f"wrote {output}")
    print(f"http status: {response.status_code}")
    print(f"imports operations: {operations}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
