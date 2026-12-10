"""Import task orchestration: state machine, row scoring and job bodies."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.enums import CANCELLABLE_STATUSES, BatchStatus, RowAction, SourceType
from app.core.errors import InvalidStateError, NotFoundError, ValidationFailedError
from app.core.progress import ProgressTracker
from app.deps.identity import Principal
from app.models.base import utcnow
from app.models.tables import ImportBatch, ImportMapping, ImportRow
from app.repositories import imports as repo
from app.services import parse_service
from app.services.background import TaskRunner
from app.services.existing_index import DatabaseExistingIndexProvider
from app.services.reconcile import ReconcileOptions, reconcile_rows, summarise
from app.services.schema_catalog import get_schema

JOB_ROWS_PER_BATCH = 25


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ImportService:
    """Business logic behind the ``/api/imports`` routes."""

    def __init__(
        self,
        session_factory,
        storage_root: Path,
        progress: ProgressTracker,
        runner: TaskRunner,
        *,
        parse_preview_rows: int = 200,
        upload_max_bytes: int = 20 * 1024 * 1024,
    ) -> None:
        self.session_factory = session_factory
        self.storage_root = Path(storage_root)
        self.progress = progress
        self.runner = runner
        self.parse_preview_rows = parse_preview_rows
        self.upload_max_bytes = upload_max_bytes

    # ------------------------------------------------------------------ upload
    def create_batch(
        self,
        session: Session,
        principal: Principal,
        *,
        file_name: str,
        data: bytes,
        source_type: SourceType,
        site_id: uuid.UUID,
    ) -> ImportBatch:
        if len(data) > self.upload_max_bytes:
            from app.core.errors import PayloadTooLargeError

            raise PayloadTooLargeError(
                "The uploaded file exceeds the configured size limit.",
                {"limit_bytes": self.upload_max_bytes, "size_bytes": len(data)},
            )
        parse_service.ensure_supported(file_name)
        schema = get_schema(source_type)
        sheets = parse_service.parse_workbook(data, file_name, self.parse_preview_rows)
        chosen = parse_service.select_sheet(sheets, schema)
        mapping = parse_service.match_columns(chosen.headers, schema)
        mapping.sheet_name = chosen.name

        batch = ImportBatch(
            org_id=principal.org_id,
            site_id=site_id,
            source_type=source_type.value,
            status=BatchStatus.PARSED.value,
            file_name=Path(file_name).name[:255],
            file_size=len(data),
            file_checksum=parse_service.checksum(data),
            stored_path="",
            sheets=[
                {
                    "name": sheet.name,
                    "index": sheet.index,
                    "header_row": sheet.header_row,
                    "columns": sheet.headers,
                    "data_row_count": sheet.data_row_count,
                    "sample_rows": _json_safe(sheet.rows[: parse_service.PREVIEW_SAMPLE_ROWS]),
                }
                for sheet in sheets
            ],
            mapping={
                "selected_sheet": chosen.name,
                "column_to_field": mapping.column_to_field,
                "field_to_column": mapping.field_to_column,
                "matches": _json_safe([match.__dict__ for match in mapping.matches]),
                "missing_required": mapping.missing_required,
                "unmapped_columns": mapping.unmapped_columns,
            },
            total_rows=chosen.data_row_count,
            created_by=principal.user_id,
            message=f"Parsed {chosen.data_row_count} rows from sheet {chosen.name!r}.",
        )
        session.add(batch)
        session.flush()

        stored = self._store_file(batch, file_name, data)
        batch.stored_path = stored

        session.add(
            ImportMapping(
                org_id=batch.org_id,
                site_id=batch.site_id,
                batch_id=batch.id,
                revision=1,
                sheet_name=chosen.name,
                column_mapping=mapping.field_to_column,
                mapping_override={},
                unmatched_columns=mapping.missing_required,
                created_by=principal.user_id,
            )
        )

        self._score_rows(session, batch, sheets, chosen.name, mapping.field_to_column, principal)
        repo.recompute_counters(session, batch)
        return batch

    def _store_file(self, batch: ImportBatch, file_name: str, data: bytes) -> str:
        directory = self.storage_root / str(batch.org_id) / str(batch.id)
        directory.mkdir(parents=True, exist_ok=True)
        suffix = parse_service.file_suffix(file_name) or ".bin"
        target = directory / f"source{suffix}"
        target.write_bytes(data)
        return target.relative_to(self.storage_root).as_posix()

    def _score_rows(
        self,
        session: Session,
        batch: ImportBatch,
        sheets: list[parse_service.ParsedSheet],
        sheet_name: str,
        field_to_column: dict[str, str],
        principal: Principal,
    ) -> int:
        schema = get_schema(SourceType(batch.source_type))
        sheet = parse_service.find_sheet(sheets, sheet_name)
        provider = DatabaseExistingIndexProvider(session, batch)
        decisions = reconcile_rows(
            [(index + 1, raw) for index, raw in enumerate(sheet.rows)],
            field_to_column,
            schema,
            provider.snapshot(),
            sheet_name,
        )
        session.execute(
            update(ImportRow)
            .where(ImportRow.batch_id == batch.id)
            .values(deleted_at=utcnow())
        )
        for decision in decisions:
            session.add(
                ImportRow(
                    org_id=batch.org_id,
                    site_id=batch.site_id,
                    batch_id=batch.id,
                    row_number=decision.row_number,
                    sheet_name=decision.sheet_name,
                    business_key=decision.business_key,
                    action=decision.action.value,
                    severity=decision.severity.value,
                    issue_codes=decision.issue_codes,
                    raw_data=_json_safe(decision.raw_data),
                    mapped_data=_json_safe(decision.mapped_data),
                    diff=_json_safe(decision.diff),
                    issues=_json_safe(decision.issues),
                    committed=False,
                    created_by=principal.user_id,
                )
            )
        session.flush()
        return len(decisions)

    # ---------------------------------------------------------------- mapping
    def update_mapping(
        self,
        session: Session,
        principal: Principal,
        batch: ImportBatch,
        *,
        sheet_name: str | None,
        mapping_override: dict[str, str | None],
        confirm: bool,
    ) -> dict[str, Any]:
        self._require_status(batch, {BatchStatus.PARSED, BatchStatus.DRY_RUN_READY, BatchStatus.DRY_RUN_FAILED}, "update the mapping")
        schema = get_schema(SourceType(batch.source_type))
        sheets = parse_service.parse_workbook(
            self._read_stored_file(batch), batch.file_name, self.parse_preview_rows
        )
        target_sheet = sheet_name or batch.mapping.get("selected_sheet")
        sheet = parse_service.find_sheet(sheets, target_sheet)

        base = parse_service.match_columns(sheet.headers, schema)
        base.sheet_name = sheet.name
        merged = dict(base.field_to_column)
        # A null value means "unmap this field", so the None entries are kept.
        merged.update({key: value for key, value in mapping_override.items()})
        effective = parse_service.apply_override(base, sheet.headers, schema, merged)

        latest = repo.latest_mapping(session, batch.id)
        revision = (latest.revision if latest else 0) + 1
        session.add(
            ImportMapping(
                org_id=batch.org_id,
                site_id=batch.site_id,
                batch_id=batch.id,
                revision=revision,
                sheet_name=sheet.name,
                column_mapping=effective.field_to_column,
                mapping_override={key: value for key, value in mapping_override.items()},
                unmatched_columns=effective.missing_required,
                created_by=principal.user_id,
            )
        )
        batch.mapping = {
            "selected_sheet": sheet.name,
            "column_to_field": effective.column_to_field,
            "field_to_column": effective.field_to_column,
            "matches": _json_safe([match.__dict__ for match in effective.matches]),
            "missing_required": effective.missing_required,
            "unmapped_columns": effective.unmapped_columns,
            "revision": revision,
        }
        rescored = self._score_rows(session, batch, sheets, sheet.name, effective.field_to_column, principal)
        repo.recompute_counters(session, batch)
        batch.message = f"Mapping confirmed (revision {revision})."
        session.flush()
        return {
            "sheet": sheet,
            "mapping": effective,
            "revision": revision,
            "rows_rescored": rescored,
        }

    def _read_stored_file(self, batch: ImportBatch) -> bytes:
        path = self.storage_root / batch.stored_path
        return path.read_bytes()

    # ------------------------------------------------------------- transitions
    @staticmethod
    def _require_status(batch: ImportBatch, allowed: set[BatchStatus], action: str) -> None:
        current = BatchStatus(batch.status)
        if current not in allowed:
            raise InvalidStateError(
                f"Cannot {action} a batch in status {current.value!r}.",
                {
                    "current_status": current.value,
                    "allowed_statuses": sorted(status.value for status in allowed),
                },
            )

    def _transition(self, session: Session, batch: ImportBatch, target: BatchStatus, extra: dict[str, Any] | None = None) -> uuid.UUID:
        token = uuid.uuid4()
        batch.status = target.value
        batch.operation_token = token
        for key, value in (extra or {}).items():
            setattr(batch, key, value)
        session.flush()
        return token

    def start_dry_run(self, session: Session, principal: Principal, batch: ImportBatch) -> uuid.UUID:
        self._require_status(batch, {BatchStatus.PARSED, BatchStatus.DRY_RUN_READY, BatchStatus.DRY_RUN_FAILED}, "start a dry-run for")
        if batch.mapping.get("missing_required"):
            raise ValidationFailedError(
                "The mapping is incomplete; map every required field before running a dry-run.",
                {"missing_required": batch.mapping.get("missing_required", [])},
            )
        token = self._transition(
            session,
            batch,
            BatchStatus.DRY_RUN_READY,
            {"processed_rows": 0, "progress_percent": 0, "message": "Dry-run queued.", "finished_at": None},
        )
        batch_id = batch.id
        total = int(batch.total_rows)
        self.progress.register(batch_id, token, "dry_run", total, BatchStatus.DRY_RUN_READY.value)
        self.runner.submit(lambda: self._run_dry_run(batch_id, token), name="imports.dry_run")
        return token

    def start_commit(self, session: Session, principal: Principal, batch: ImportBatch, *, skip_error_rows: bool) -> uuid.UUID:
        self._require_status(batch, {BatchStatus.DRY_RUN_READY, BatchStatus.DRY_RUN_FAILED}, "commit")
        counts = repo.count_rows(session, batch.id)
        if counts["error"] and not skip_error_rows:
            raise InvalidStateError(
                "The batch still contains error rows; enable skip_error_rows to commit the valid rows only.",
                {"current_status": batch.status, "error_rows": counts["error"], "skip_error_rows": skip_error_rows},
            )
        token = self._transition(
            session,
            batch,
            BatchStatus.COMMITTING,
            {
                "skip_error_rows": skip_error_rows,
                "processed_rows": 0,
                "progress_percent": 0,
                "committed_rows": 0,
                "message": "Commit queued.",
                "finished_at": None,
            },
        )
        batch_id = batch.id
        self.progress.register(batch_id, token, "commit", counts["create"] + counts["update"], BatchStatus.COMMITTING.value)
        self.runner.submit(lambda: self._run_commit(batch_id, token), name="imports.commit")
        return token

    def start_rollback(self, session: Session, principal: Principal, batch: ImportBatch, *, reason: str) -> uuid.UUID:
        self._require_status(batch, {BatchStatus.COMMITTED}, "roll back")
        token = self._transition(
            session,
            batch,
            BatchStatus.ROLLING_BACK,
            {"rollback_reason": reason, "processed_rows": 0, "progress_percent": 0, "message": "Rollback queued."},
        )
        batch_id = batch.id
        self.progress.register(batch_id, token, "rollback", int(batch.committed_rows or 0), BatchStatus.ROLLING_BACK.value)
        self.runner.submit(lambda: self._run_rollback(batch_id, token), name="imports.rollback")
        return token

    def cancel(self, session: Session, principal: Principal, batch: ImportBatch, *, reason: str | None) -> ImportBatch:
        current = BatchStatus(batch.status)
        if current not in CANCELLABLE_STATUSES:
            raise InvalidStateError(
                f"Cannot cancel a batch in status {current.value!r}.",
                {
                    "current_status": current.value,
                    "allowed_statuses": sorted(status.value for status in CANCELLABLE_STATUSES),
                },
            )
        batch.status = BatchStatus.CANCELLED.value
        batch.finished_at = utcnow()
        batch.progress_percent = 0
        batch.message = "Cancelled." + (f" Reason: {reason}" if reason else "")
        session.flush()
        self.progress.drop(batch.id)
        return batch

    # ------------------------------------------------------------------ jobs
    def _job_session(self):
        return self.session_factory()

    def _load_for_job(self, session: Session, batch_id: uuid.UUID, token: uuid.UUID) -> ImportBatch | None:
        batch = session.execute(
            select(ImportBatch).where(ImportBatch.id == batch_id).with_for_update()
        ).scalar_one_or_none()
        if batch is None or batch.operation_token != token:
            return None
        return batch

    def _run_dry_run(self, batch_id: uuid.UUID, token: uuid.UUID) -> None:
        session = self._job_session()
        try:
            batch = self._load_for_job(session, batch_id, token)
            if batch is None:
                return
            rows = repo.all_rows(session, batch_id)
            total = len(rows)
            schema = get_schema(SourceType(batch.source_type))
            for processed, _row in enumerate(rows, start=1):
                if processed % JOB_ROWS_PER_BATCH == 0:
                    self.progress.update(batch_id, token, processed, total)
            stats_input = []
            for row in rows:
                stats_input.append(_DecisionView(row))
            stats = summarise(stats_input)  # type: ignore[arg-type]
            ratio = (stats.error / total) if total else 0.0
            options = ReconcileOptions()
            blockers: list[str] = []
            if ratio > options.max_error_ratio:
                blockers.append(
                    f"{stats.error} of {total} rows are errors ({ratio:.0%}), above the {options.max_error_ratio:.0%} limit."
                )
            if batch.mapping.get("missing_required"):
                blockers.append("Required fields without a column: " + ", ".join(batch.mapping["missing_required"]))
            if total == 0:
                blockers.append("The selected sheet has no data rows.")
            batch.create_count = stats.create
            batch.update_count = stats.update
            batch.skip_count = stats.skip
            batch.error_count = stats.error
            batch.warning_count = stats.warning
            batch.processed_rows = total
            batch.progress_percent = 100
            batch.finished_at = utcnow()
            if blockers:
                batch.status = BatchStatus.DRY_RUN_FAILED.value
                batch.message = "Dry-run failed."
                batch.error_detail = {"blockers": blockers, "schema": schema.source_type.value}
            else:
                batch.status = BatchStatus.DRY_RUN_READY.value
                batch.message = f"Dry-run ready: {stats.create} create, {stats.update} update, {stats.skip} skip, {stats.error} error."
                batch.error_detail = None
            session.commit()
            self.progress.finish(batch_id, token, batch.status, total)
        except Exception as exc:  # pragma: no cover - defensive job boundary
            session.rollback()
            self._mark_failed(batch_id, token, "dry-run", exc)
        finally:
            session.close()

    def _run_commit(self, batch_id: uuid.UUID, token: uuid.UUID) -> None:
        session = self._job_session()
        try:
            batch = self._load_for_job(session, batch_id, token)
            if batch is None:
                return
            rows = repo.all_rows(session, batch_id)
            provider = DatabaseExistingIndexProvider(session, batch)
            processed = 0
            written = 0
            total = sum(1 for row in rows if row.action in {RowAction.CREATE.value, RowAction.UPDATE.value})
            for row in rows:
                if row.action == RowAction.CREATE.value and row.business_key:
                    provider.apply_create(row.business_key, row.mapped_data)
                    row.committed = True
                    row.committed_at = utcnow()
                    written += 1
                elif row.action == RowAction.UPDATE.value and row.business_key:
                    provider.apply_update(row.business_key, row.mapped_data)
                    row.committed = True
                    row.committed_at = utcnow()
                    written += 1
                processed += 1
                if processed % JOB_ROWS_PER_BATCH == 0:
                    self.progress.update(batch_id, token, processed, total)
            batch.status = BatchStatus.COMMITTED.value
            batch.committed_rows = written
            batch.processed_rows = len(rows)
            batch.progress_percent = 100
            batch.committed_at = utcnow()
            batch.finished_at = utcnow()
            batch.message = f"Committed {written} rows; {len(rows) - written} rows skipped or in error."
            session.commit()
            self.progress.finish(batch_id, token, BatchStatus.COMMITTED.value, total)
        except Exception as exc:  # pragma: no cover - defensive job boundary
            session.rollback()
            self._mark_failed(batch_id, token, "commit", exc)
        finally:
            session.close()

    def _run_rollback(self, batch_id: uuid.UUID, token: uuid.UUID) -> None:
        session = self._job_session()
        try:
            batch = self._load_for_job(session, batch_id, token)
            if batch is None:
                return
            rows = [row for row in repo.all_rows(session, batch_id) if row.committed]
            provider = DatabaseExistingIndexProvider(session, batch)
            reverted = 0
            processed = 0
            for row in reversed(rows):
                if row.action == RowAction.CREATE.value and row.business_key:
                    if provider.revert_created(row.business_key):
                        reverted += 1
                elif row.action == RowAction.UPDATE.value and row.business_key:
                    previous = row.diff.get("previous") or {}
                    provider.revert_updated(row.business_key, previous)
                    reverted += 1
                row.committed = False
                row.committed_at = None
                processed += 1
                if processed % JOB_ROWS_PER_BATCH == 0:
                    self.progress.update(batch_id, token, processed, len(rows))
            batch.status = BatchStatus.ROLLED_BACK.value
            batch.rolled_back_rows = reverted
            batch.processed_rows = len(rows)
            batch.progress_percent = 100
            batch.rolled_back_at = utcnow()
            batch.finished_at = utcnow()
            batch.message = f"Rolled back {reverted} rows."
            session.commit()
            self.progress.finish(batch_id, token, BatchStatus.ROLLED_BACK.value, len(rows))
        except Exception as exc:  # pragma: no cover - defensive job boundary
            session.rollback()
            self._mark_failed(batch_id, token, "rollback", exc)
        finally:
            session.close()

    def _mark_failed(self, batch_id: uuid.UUID, token: uuid.UUID, phase: str, exc: Exception) -> None:
        session = self._job_session()
        try:
            batch = self._load_for_job(session, batch_id, token)
            if batch is None:
                return
            batch.status = BatchStatus.FAILED.value
            batch.message = f"{phase} failed."
            batch.error_detail = {"phase": phase, "error_type": type(exc).__name__}
            batch.finished_at = utcnow()
            session.commit()
            self.progress.finish(batch_id, token, BatchStatus.FAILED.value)
        finally:
            session.close()


class _DecisionView:
    """Adapter so persisted rows re-use :func:`summarise`."""

    __slots__ = ("action", "severity", "issue_codes")

    def __init__(self, row: ImportRow) -> None:
        self.action = RowAction(row.action)
        from app.core.enums import Severity as _Severity

        self.severity = _Severity(row.severity)
        self.issue_codes = list(row.issue_codes or [])


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def load_batch_or_404(session: Session, principal: Principal, batch_id: uuid.UUID, *, for_update: bool = False) -> ImportBatch:
    batch = repo.get_batch(session, principal, batch_id, for_update=for_update)
    if batch is None:
        raise NotFoundError("Import batch not found.", {"id": str(batch_id)})
    return batch
