"""Diagnostic helper: print sessions and schemas of the configured database.

Read-only. Useful when a test run seems stuck on a lock.
"""

from __future__ import annotations

import os

from sqlalchemy import create_engine, text


def main() -> int:
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not configured")
        return 2
    engine = create_engine(url)
    with engine.connect() as connection:
        rows = connection.execute(text(
            "select pid, state, wait_event_type, left(query, 100) as q from pg_stat_activity "
            "where datname = current_database() and pid <> pg_backend_pid()"
        )).fetchall()
        for row in rows:
            print(row)
        schemas = connection.execute(text(
            "select nspname from pg_namespace where nspname like 'imports\_%'"
        )).fetchall()
        print("schemas:", [item[0] for item in schemas])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
