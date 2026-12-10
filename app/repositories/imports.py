"""Queries over the import tables; every read is scoped by org and site."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Select, case, func, select
from sqlalchemy.orm import Session

from app.core.enums import BatchStatus, RowAction, Severity
from app.deps.identity import Principal
from app.models.tables import ImportBatch, ImportMapping, ImportRow


def scoped(principal: Principal) -> Select[tuple[ImportBatch]]:
    """Base select restricted to the caller organization and site scope."""
    return select(ImportBatch).where(
        ImportBatch.org_id == principal.org_id,
        ImportBatch.site_id.in_(list(principal.site_ids)),
        ImportBatch.deleted_at.is_(None),
    )


def get_batch(session: Session, principal: Principal, batch_id: uuid.UUID, *, for_update: bool = False) -> ImportBatch | None:
    statement = scoped(principal).where(ImportBatch.id == batch_id)
    if for_update:
        statement = statement.with_for_update()
    return session.execute(statement).scalar_one_or_none()


def list_batches(
    session: Session,
    principal: Principal,
    *,
    source_type: str | None,
    status: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    page: int,
    page_size: int,
) -> tuple[list[ImportBatch], int]:
    statement = scoped(principal)
    if source_type:
        statement = statement.where(ImportBatch.source_type == source_type)
    if status:
        statement = statement.where(ImportBatch.status == status)
    if created_from is not None:
        statement = statement.where(ImportBatch.created_at >= created_from)
    if created_to is not None:
        statement = statement.where(ImportBatch.created_at <= created_to)

    count_statement = select(func.count()).select_from(statement.order_by(None).subquery())
    total = int(session.execute(count_statement).scalar_one())
    rows = (
        session.execute(
            statement.order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return list(rows), total


def latest_mapping(session: Session, batch_id: uuid.UUID) -> ImportMapping | None:
    return session.execute(
        select(ImportMapping)
        .where(ImportMapping.batch_id == batch_id, ImportMapping.deleted_at.is_(None))
        .order_by(ImportMapping.revision.desc())
        .limit(1)
    ).scalar_one_or_none()


def list_rows(
    session: Session,
    batch_id: uuid.UUID,
    *,
    action: str | None,
    severity: str | None,
    issue_code: str | None,
    business_key: str | None,
    page: int,
    page_size: int,
) -> tuple[list[ImportRow], int]:
    statement = select(ImportRow).where(ImportRow.batch_id == batch_id, ImportRow.deleted_at.is_(None))
    if action:
        statement = statement.where(ImportRow.action == action)
    if severity:
        statement = statement.where(ImportRow.severity == severity)
    if issue_code:
        statement = statement.where(ImportRow.issue_codes.contains([issue_code]))
    if business_key:
        statement = statement.where(ImportRow.business_key == business_key)

    count_statement = select(func.count()).select_from(statement.order_by(None).subquery())
    total = int(session.execute(count_statement).scalar_one())
    rows = (
        session.execute(
            statement.order_by(ImportRow.row_number.asc()).offset((page - 1) * page_size).limit(page_size)
        )
        .scalars()
        .all()
    )
    return list(rows), total


def all_rows(session: Session, batch_id: uuid.UUID) -> list[ImportRow]:
    return list(
        session.execute(
            select(ImportRow).where(ImportRow.batch_id == batch_id, ImportRow.deleted_at.is_(None)).order_by(ImportRow.row_number)
        )
        .scalars()
        .all()
    )


def issue_summary(session: Session, batch_id: uuid.UUID) -> list[dict[str, Any]]:
    """Count of rows per issue code, most frequent first."""
    rows = session.execute(
        select(
            func.jsonb_array_elements_text(ImportRow.issue_codes).label("code"),
            ImportRow.severity,
        ).where(ImportRow.batch_id == batch_id, ImportRow.deleted_at.is_(None))
    ).all()
    counts: dict[tuple[str, str], int] = {}
    for code, severity in rows:
        key = (code, severity)
        counts[key] = counts.get(key, 0) + 1
    summary = [
        {"issue_code": code, "severity": severity, "rows": count}
        for (code, severity), count in sorted(counts.items(), key=lambda item: (-item[1], item[0][0]))
    ]
    return summary


def sheet_summary(session: Session, batch_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = session.execute(
        select(
            ImportRow.sheet_name,
            func.count().label("rows"),
            func.count().filter(ImportRow.action == RowAction.CREATE.value).label("create"),
            func.count().filter(ImportRow.action == RowAction.UPDATE.value).label("update"),
            func.count().filter(ImportRow.action == RowAction.SKIP.value).label("skip"),
            func.count().filter(ImportRow.action == RowAction.ERROR.value).label("error"),
            func.count().filter(ImportRow.severity == Severity.WARNING.value).label("warning"),
        )
        .where(ImportRow.batch_id == batch_id, ImportRow.deleted_at.is_(None))
        .group_by(ImportRow.sheet_name)
        .order_by(ImportRow.sheet_name)
    ).all()
    return [
        {
            "sheet_name": row[0],
            "rows": int(row[1]),
            "create": int(row[2]),
            "update": int(row[3]),
            "skip": int(row[4]),
            "error": int(row[5]),
            "warning": int(row[6]),
        }
        for row in rows
    ]


def sample_error_rows(session: Session, batch_id: uuid.UUID, limit: int = 20) -> list[dict[str, Any]]:
    rows = (
        session.execute(
            select(ImportRow)
            .where(ImportRow.batch_id == batch_id, ImportRow.action == RowAction.ERROR.value)
            .order_by(ImportRow.row_number)
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return [
        {
            "row_number": row.row_number,
            "business_key": row.business_key,
            "issue_codes": ",".join(row.issue_codes),
            "message": "; ".join(issue.get("message", "") for issue in row.issues) or "",
        }
        for row in rows
    ]


def count_rows(session: Session, batch_id: uuid.UUID) -> dict[str, int]:
    row = session.execute(
        select(
            func.count().label("total"),
            func.count().filter(ImportRow.action == RowAction.CREATE.value).label("create"),
            func.count().filter(ImportRow.action == RowAction.UPDATE.value).label("update"),
            func.count().filter(ImportRow.action == RowAction.SKIP.value).label("skip"),
            func.count().filter(ImportRow.action == RowAction.ERROR.value).label("error"),
            func.count().filter(ImportRow.severity == Severity.WARNING.value).label("warning"),
            func.count().filter(ImportRow.committed.is_(True)).label("committed"),
        ).where(ImportRow.batch_id == batch_id, ImportRow.deleted_at.is_(None))
    ).one()
    return {
        "total": int(row.total),
        "create": int(row.create),
        "update": int(row.update),
        "skip": int(row.skip),
        "error": int(row.error),
        "warning": int(row.warning),
        "committed": int(row.committed),
    }


def recompute_counters(session: Session, batch: ImportBatch) -> None:
    counts = count_rows(session, batch.id)
    batch.total_rows = counts["total"]
    batch.create_count = counts["create"]
    batch.update_count = counts["update"]
    batch.skip_count = counts["skip"]
    batch.error_count = counts["error"]
    batch.warning_count = counts["warning"]


def status_histogram(session: Session, principal: Principal) -> list[dict[str, Any]]:
    rows = session.execute(
        select(ImportBatch.status, func.count()).where(
            ImportBatch.org_id == principal.org_id,
            ImportBatch.site_id.in_(list(principal.site_ids)),
            ImportBatch.deleted_at.is_(None),
        ).group_by(ImportBatch.status)
    ).all()
    return [{"status": status, "count": int(count)} for status, count in rows]
