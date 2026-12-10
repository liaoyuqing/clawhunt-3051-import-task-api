"""``python -m app`` starts the service on the port given by ``PORT`` (default 8000)."""

from __future__ import annotations

import os

import uvicorn

from app.main import create_app, ensure_schema

app = create_app()
ensure_schema(app.state.db.engine)


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level=os.environ.get("LOG_LEVEL", "info"))


if __name__ == "__main__":
    main()
