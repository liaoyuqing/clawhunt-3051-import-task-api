"""Provider of the existing target records used for create/update detection.

**Integration point.** The real member data lives behind the data service of
the platform; this module defines the seam. ``DatabaseExistingIndexProvider``
is a working local provider: it keeps the current state of imported records in
the ``import_target_records`` table so commit and rollback are fully testable
end to end. Replace the provider (one class) once the member master data
service is available; the import service only depends on the protocol.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.base import Base, TimestampMixin
from app.models.tables import ImportBatch
from sqlalchemy import Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column
import uuid


class TargetRecord(TimestampMixin, Base):
    """Current state of a business record written by imports (local provider)."""

    __tablename__ = "import_target_records"

    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    business_key: Mapped[str] = mapped_column(String(255), nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_batch_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)

    __table_args__ = (
        Index("uq_import_target_records_scope", "org_id", "site_id", "source_type", "business_key", unique=True),
    )


@runtime_checkable
class ExistingIndexProvider(Protocol):
    def snapshot(self) -> dict[str, dict[str, Any]]:
        """Return ``{business_key: {"id": ..., **current_values}}`` for the batch scope."""

    def apply_create(self, business_key: str, values: dict[str, Any]) -> dict[str, Any]:
        """Persist a new record and return it including its ``id``."""

    def apply_update(self, business_key: str, values: dict[str, Any]) -> dict[str, Any]:
        """Overwrite the mutable values of an existing record and return it."""

    def revert_created(self, business_key: str) -> bool:
        """Delete a record created by the batch being rolled back."""

    def revert_updated(self, business_key: str, previous: dict[str, Any]) -> None:
        """Restore the values a record had before the batch updated it."""


@dataclass
class LocalTargetStore:
    """In-memory provider used by unit tests and by the ``memory`` backend."""

    records: dict[str, dict[str, Any]] = field(default_factory=dict)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {key: dict(value) for key, value in self.records.items()}

    def apply_create(self, business_key: str, values: dict[str, Any]) -> dict[str, Any]:
        record = {"id": f"local-{len(self.records) + 1}", **values}
        self.records[business_key] = record
        return dict(record)

    def apply_update(self, business_key: str, values: dict[str, Any]) -> dict[str, Any]:
        record = self.records.setdefault(business_key, {"id": f"local-{business_key}"})
        record.update(values)
        return dict(record)

    def revert_created(self, business_key: str) -> bool:
        return self.records.pop(business_key, None) is not None

    def revert_updated(self, business_key: str, previous: dict[str, Any]) -> None:
        record = self.records.get(business_key)
        if record is None:
            self.records[business_key] = dict(previous)
            return
        record.update(previous)


class DatabaseExistingIndexProvider:
    """Provider backed by the ``import_target_records`` table.

    One instance wraps one ``Session`` and one batch, so every write stays
    inside the caller transaction and rollback of the transaction undoes it.
    """

    def __init__(self, session: Session, batch: ImportBatch) -> None:
        self.session = session
        self.batch = batch

    def snapshot(self) -> dict[str, dict[str, Any]]:
        rows = self.session.execute(
            select(TargetRecord).where(
                TargetRecord.org_id == self.batch.org_id,
                TargetRecord.site_id == self.batch.site_id,
                TargetRecord.source_type == self.batch.source_type,
            )
        ).scalars().all()
        return {
            row.business_key: {**row.data, "id": str(row.id), "_version": row.version} for row in rows
        }

    def _get(self, business_key: str) -> TargetRecord | None:
        return self.session.execute(
            select(TargetRecord).where(
                TargetRecord.org_id == self.batch.org_id,
                TargetRecord.site_id == self.batch.site_id,
                TargetRecord.source_type == self.batch.source_type,
                TargetRecord.business_key == business_key,
            )
        ).scalar_one_or_none()

    def apply_create(self, business_key: str, values: dict[str, Any]) -> dict[str, Any]:
        record = TargetRecord(
            org_id=self.batch.org_id,
            site_id=self.batch.site_id,
            source_type=self.batch.source_type,
            business_key=business_key,
            data=dict(values),
            version=1,
            created_by=self.batch.created_by,
            last_batch_id=self.batch.id,
        )
        self.session.add(record)
        self.session.flush()
        return {**record.data, "id": str(record.id)}

    def apply_update(self, business_key: str, values: dict[str, Any]) -> dict[str, Any]:
        record = self._get(business_key)
        if record is None:
            return self.apply_create(business_key, values)
        record.data = {**record.data, **values}
        record.version = record.version + 1
        record.last_batch_id = self.batch.id
        self.session.flush()
        return {**record.data, "id": str(record.id)}

    def revert_created(self, business_key: str) -> bool:
        record = self._get(business_key)
        if record is None or record.last_batch_id != self.batch.id or record.version != 1:
            return False
        self.session.delete(record)
        self.session.flush()
        return True

    def revert_updated(self, business_key: str, previous: dict[str, Any]) -> None:
        record = self._get(business_key)
        if record is None:
            return
        data = dict(previous)
        data.pop("id", None)
        data.pop("_version", None)
        record.data = data
        record.version = max(1, int(previous.get("_version", record.version - 1)))
        self.session.flush()


def count_target_records(session: Session, batch: ImportBatch) -> int:
    return int(
        session.execute(
            select(func.count()).select_from(TargetRecord).where(
                TargetRecord.org_id == batch.org_id,
                TargetRecord.site_id == batch.site_id,
                TargetRecord.source_type == batch.source_type,
            )
        ).scalar_one()
    )
