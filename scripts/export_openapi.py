"""Export the OpenAPI document of the imports service to JSON.

Usage:  python scripts/export_openapi.py [output_path]

The exporter never opens a database connection: it validates the ``DATABASE_URL``
environment variable lazily (through the engine factory) and the settings object
is injected directly, so the document is generated without side effects.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import Settings
from app.core.db import Database
from app.main import create_app
from sqlalchemy import create_engine

DEFAULT_OUTPUT = ROOT / "docs" / "api" / "openapi.json"


def build_document() -> dict:
    """Render the OpenAPI schema without touching a real database."""
    settings = Settings(database_url="sqlite+pysqlite:///:memory:", background_mode="inline")
    engine = create_engine("sqlite+pysqlite:///:memory:")
    app = create_app(settings, database=Database(engine), storage_root=ROOT / "var" / "imports")
    return app.openapi()


def main(argv: list[str]) -> int:
    output = Path(argv[1]) if len(argv) > 1 else DEFAULT_OUTPUT
    output.parent.mkdir(parents=True, exist_ok=True)
    document = build_document()
    output.write_text(json.dumps(document, indent=2, ensure_ascii=False, sort_keys=False), encoding="utf-8")
    paths = sorted(path for path in document["paths"] if path.startswith("/api/imports"))
    print(f"wrote {output}")
    print(f"imports paths: {len(paths)}")
    for path in paths:
        methods = ",".join(sorted(method.upper() for method in document["paths"][path]))
        print(f"  {methods:7s} {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
