"""REST endpoints of the import task module (OpenAPI tag ``imports``)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal, Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.enums import BatchStatus, ReportFormat, RowAction, Severity, SourceType
from app.core.errors import OPENAPI_ERROR_RESPONSES, ValidationFailedError
from app.core.progress import ProgressTracker
from app.deps.identity import Principal, get_current_principal
from app.deps.session import get_progress_tracker, get_services, get_session
from app.models.base import utcnow
from app.models.tables import ImportBatch
from app.repositories import imports as repo
from app.schemas.common import AcceptedResponse, Page
from app.schemas.imports import (
    BatchCounts,
    BatchDetail,
    BatchSummary,
    CancelRequest,
    CancelResponse,
    ColumnMatch,
    CommitRequest,
    CommitResponse,
    CreateImportResponse,
    DryRunPolicies,
    DryRunResponse,
    ImportRowPreview,
    MappingPreview,
    MappingResponse,
    MappingUpdateRequest,
    ParseSummary,
    ProgressResponse,
    ReportResponse,
    ReportSection,
    RollbackRequest,
    RollbackResponse,
    RowDiff,
    RowDiffEntry,
    RowIssue,
    RowListResponse,
    SheetInfo,
)
from app.services.import_service import ImportService, load_batch_or_404
from app.services.report import XLSX_CONTENT_TYPE, build_sections, render_xlsx, report_filename

router = APIRouter(prefix="/imports", tags=["imports"], responses=OPENAPI_ERROR_RESPONSES)

SessionDep = Annotated[Session, Depends(get_session)]
PrincipalDep = Annotated[Principal, Depends(get_current_principal)]
ServiceDep = Annotated[ImportService, Depends(get_services)]
TrackerDep = Annotated[ProgressTracker, Depends(get_progress_tracker)]


_RUNNING_STATUSES = {
    BatchStatus.DRY_RUN_READY.value,
    BatchStatus.DRY_RUN_FAILED.value,
    BatchStatus.COMMITTING.value,
    BatchStatus.ROLLING_BACK.value,
}


def _counts(batch: ImportBatch) -> BatchCounts:
    return BatchCounts(
        total_rows=batch.total_rows,
        create=batch.create_count,
        update=batch.update_count,
        skip=batch.skip_count,
        error=batch.error_count,
        warning=batch.warning_count,
        processed=batch.processed_rows,
        committed=batch.committed_rows,
        rolled_back=batch.rolled_back_rows,
    )


def _summary(batch: ImportBatch) -> dict[str, Any]:
    return {
        "id": str(batch.id),
        "org_id": str(batch.org_id),
        "site_id": str(batch.site_id),
        "source_type": SourceType(batch.source_type),
        "status": BatchStatus(batch.status),
        "file_name": batch.file_name,
        "file_size": batch.file_size,
        "total_rows": batch.total_rows,
        "counts": _counts(batch),
        "progress_percent": batch.progress_percent,
        "message": batch.message,
        "created_at": batch.created_at,
        "created_by": str(batch.created_by) if batch.created_by else None,
        "updated_at": batch.updated_at,
        "committed_at": batch.committed_at,
        "rolled_back_at": batch.rolled_back_at,
    }


def _detail(batch: ImportBatch, session: Session) -> BatchDetail:
    mapping = batch.mapping or {}
    matches = [ColumnMatch(**item) for item in mapping.get("matches", [])]
    preview = MappingPreview(
        sheet_name=mapping.get("selected_sheet") or "",
        matches=matches,
        missing_required=list(mapping.get("missing_required") or []),
        unmapped_columns=list(mapping.get("unmapped_columns") or []),
    )
    return BatchDetail(
        **_summary(batch),
        file_checksum=batch.file_checksum,
        sheets=[SheetInfo(**sheet) for sheet in (batch.sheets or [])],
        mapping_preview=[preview],
        selected_sheet=mapping.get("selected_sheet"),
        column_mapping=dict(mapping.get("field_to_column") or {}),
        mapping_revision=int(mapping.get("revision") or 1),
        unmatched_columns=list(mapping.get("missing_required") or []),
        skip_error_rows=batch.skip_error_rows,
        rollback_reason=batch.rollback_reason,
        finished_at=batch.finished_at,
    )


@router.post(
    "",
    response_model=CreateImportResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        202: {"description": "The file was accepted and parsing continues in the background; poll GET /api/imports/{batch_id}."}
    },
    summary="Create an import batch from an uploaded file",
    description=(
        "Uploads a spreadsheet (.xlsx/.xlsm/.csv), parses it synchronously and returns the batch, "
        "every sheet it contains, the automatic column matching and the row counters. "
        "The batch starts in status `parsed`."
    ),
)
def create_import(
    session: SessionDep,
    principal: PrincipalDep,
    service: ServiceDep,
    file: Annotated[UploadFile, File(description="Workbook (.xlsx/.xlsm) or CSV file.")],
    source_type: Annotated[SourceType, Form(description="Business object described by the file.")],
    site_id: Annotated[uuid.UUID, Form(description="Site the rows belong to; must be inside the caller data scope.")],
) -> CreateImportResponse:
    principal.assert_role("import:write")
    principal.assert_site(site_id)
    data = file.file.read()
    batch = service.create_batch(
        session,
        principal,
        file_name=file.filename or "upload.bin",
        data=data,
        source_type=source_type,
        site_id=site_id,
    )
    mapping = batch.mapping or {}
    matched = len(mapping.get("column_to_field") or {})
    parse_summary = ParseSummary(
        sheet_count=len(batch.sheets or []),
        selected_sheet=mapping.get("selected_sheet") or "",
        rows_parsed=batch.total_rows,
        rows_stored=batch.total_rows,
        columns_matched=matched,
        columns_unmatched=len(mapping.get("unmapped_columns") or []),
        missing_required=list(mapping.get("missing_required") or []),
        warnings=(
            ["Required field(s) missing: " + ", ".join(mapping.get("missing_required") or [])]
            if mapping.get("missing_required")
            else []
        ),
    )
    session.flush()
    return CreateImportResponse(**_detail(batch, session).model_dump(), parse_summary=parse_summary)


@router.get(
    "",
    response_model=Page[BatchSummary],
    summary="List import batches",
    description="Filter by source type, status and creation time; page size is capped at 100.",
)
def list_imports(
    session: SessionDep,
    principal: PrincipalDep,
    source_type: Annotated[SourceType | None, Query(description="Only batches of this source type.")] = None,
    status_filter: Annotated[
        BatchStatus | None,
        Query(alias="status", description="Only batches in this lifecycle status."),
    ] = None,
    created_from: Annotated[datetime | None, Query(description="Inclusive lower bound of created_at (ISO 8601).")] = None,
    created_to: Annotated[datetime | None, Query(description="Inclusive upper bound of created_at (ISO 8601).")] = None,
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="Items per page (maximum 100).")] = 20,
) -> Page[BatchSummary]:
    principal.assert_role("import:read")
    if created_from and created_to and created_from > created_to:
        raise ValidationFailedError(
            "created_from must not be later than created_to.",
            {"created_from": created_from.isoformat(), "created_to": created_to.isoformat()},
        )
    rows, total = repo.list_batches(
        session,
        principal,
        source_type=source_type.value if source_type else None,
        status=status_filter.value if status_filter else None,
        created_from=created_from,
        created_to=created_to,
        page=page,
        page_size=page_size,
    )
    total_pages = (total + page_size - 1) // page_size if total else 0
    return Page[BatchSummary](
        items=[BatchSummary(**_summary(row)) for row in rows],
        page=page,
        page_size=page_size,
        total=total,
        total_pages=total_pages,
    )


@router.get(
    "/{batch_id}",
    response_model=BatchDetail,
    summary="Get one import batch",
    description="Batch detail together with its row counters, sheets and effective mapping.",
)
def get_import(session: SessionDep, principal: PrincipalDep, batch_id: uuid.UUID) -> BatchDetail:
    principal.assert_role("import:read")
    batch = load_batch_or_404(session, principal, batch_id)
    return _detail(batch, session)


@router.put(
    "/{batch_id}/mapping",
    response_model=MappingResponse,
    summary="Confirm sheet and column mapping",
    description=(
        "Selects the sheet to import and applies manual mapping corrections, then re-scores every "
        "preview row with the new mapping. Allowed while the batch is parsed, dry_run_ready or dry_run_failed."
    ),
)
def update_mapping(
    session: SessionDep,
    principal: PrincipalDep,
    service: ServiceDep,
    batch_id: uuid.UUID,
    payload: MappingUpdateRequest,
) -> MappingResponse:
    principal.assert_role("import:write")
    batch = load_batch_or_404(session, principal, batch_id, for_update=True)
    result = service.update_mapping(
        session,
        principal,
        batch,
        sheet_name=payload.sheet.name if payload.sheet else None,
        mapping_override=payload.mapping_override,
        confirm=payload.confirm,
    )
    sheet = result["sheet"]
    mapping = result["mapping"]
    session.flush()
    return MappingResponse(
        id=str(batch.id),
        status=BatchStatus(batch.status),
        revision=result["revision"],
        sheet=SheetInfo(
            name=sheet.name,
            index=sheet.index,
            header_row=sheet.header_row,
            columns=sheet.headers,
            data_row_count=sheet.data_row_count,
            sample_rows=sheet.rows[:3],
        ),
        column_mapping=dict(mapping.field_to_column),
        unmatched_columns=list(mapping.missing_required),
        rows_rescored=result["rows_rescored"],
        updated_at=batch.updated_at,
    )


@router.post(
    "/{batch_id}/dry-run",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AcceptedResponse,
    responses={202: {"model": AcceptedResponse, "description": "Dry-run scheduled."}},
    summary="Start an asynchronous dry-run",
    description="Queues a dry-run that re-validates every row; poll /progress and read the result from the batch detail.",
)
def start_dry_run(
    session: SessionDep,
    principal: PrincipalDep,
    service: ServiceDep,
    batch_id: uuid.UUID,
    background: BackgroundTasks,
) -> Response:
    principal.assert_role("import:write")
    batch = load_batch_or_404(session, principal, batch_id, for_update=True)
    service.start_dry_run(session, principal, batch)
    body = AcceptedResponse(
        id=str(batch.id),
        status=BatchStatus(batch.status),
        task="dry_run",
        accepted_at=utcnow(),
    )
    # The worker re-reads the batch with SELECT ... FOR UPDATE, so this request
    # transaction must commit (and drop its row lock) before the job starts.
    session.commit()
    background.add_task(service.runner.on_request_end)
    return body


@router.get(
    "/{batch_id}/rows",
    response_model=RowListResponse,
    summary="Preview parsed rows",
    description=(
        "Paginated row preview with the proposed action, severity, issues and the diff against the "
        "existing record. Filter by action, severity or issue code."
    ),
)
def list_rows(
    session: SessionDep,
    principal: PrincipalDep,
    batch_id: uuid.UUID,
    action: Annotated[RowAction | None, Query(description="Only rows with this proposed action.")] = None,
    severity: Annotated[Severity | None, Query(description="Only rows with this severity.")] = None,
    issue_code: Annotated[str | None, Query(min_length=1, max_length=64, description="Only rows carrying this issue code.")] = None,
    business_key: Annotated[str | None, Query(max_length=255, description="Only the row with this business key.")] = None,
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    page_size: Annotated[int, Query(ge=1, le=200, description="Items per page (maximum 200).")] = 50,
) -> RowListResponse:
    principal.assert_role("import:read")
    batch = load_batch_or_404(session, principal, batch_id)
    rows, total = repo.list_rows(
        session,
        batch.id,
        action=action.value if action else None,
        severity=severity.value if severity else None,
        issue_code=issue_code,
        business_key=business_key,
        page=page,
        page_size=page_size,
    )
    items = [
        ImportRowPreview(
            id=str(row.id),
            row_number=row.row_number,
            sheet_name=row.sheet_name,
            business_key=row.business_key,
            action=RowAction(row.action),
            severity=Severity(row.severity),
            issue_codes=list(row.issue_codes or []),
            issues=[RowIssue(**issue) for issue in (row.issues or [])],
            raw_data=row.raw_data or {},
            mapped_data=row.mapped_data or {},
            diff=RowDiff(
                change_type=RowAction(row.diff.get("change_type", row.action)),
                matched_by=row.diff.get("matched_by"),
                existing_id=row.diff.get("existing_id"),
                changes=[RowDiffEntry(**change) for change in row.diff.get("changes", [])],
            ),
            committed=row.committed,
        )
        for row in rows
    ]
    total_pages = (total + page_size - 1) // page_size if total else 0
    return RowListResponse(
        items=items,
        page=page,
        page_size=page_size,
        total=total,
        total_pages=total_pages,
        summary=_counts(batch),
    )


@router.post(
    "/{batch_id}/commit",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=CommitResponse,
    summary="Commit the batch",
    description=(
        "Queues the write of every create/update row. With skip_error_rows=false the command is "
        "rejected with 409 INVALID_STATE while the batch still has error rows."
    ),
)
def commit_import(
    session: SessionDep,
    principal: PrincipalDep,
    service: ServiceDep,
    batch_id: uuid.UUID,
    payload: CommitRequest,
    background: BackgroundTasks,
) -> Response:
    principal.assert_role("import:write")
    batch = load_batch_or_404(session, principal, batch_id, for_update=True)
    service.start_commit(session, principal, batch, skip_error_rows=payload.skip_error_rows)
    if payload.note:
        batch.message = f"Commit queued. {payload.note[:200]}"
    body = CommitResponse(**_summary(batch))
    # The worker re-reads the batch with SELECT ... FOR UPDATE, so this request
    # transaction must commit (and drop its row lock) before the job starts.
    session.commit()
    background.add_task(service.runner.on_request_end)
    return body


@router.get(
    "/{batch_id}/progress",
    response_model=ProgressResponse,
    summary="Poll job progress",
    description="processed / total / percent plus the batch status; safe to poll while a job runs.",
)
def get_progress(
    session: SessionDep,
    principal: PrincipalDep,
    tracker: TrackerDep,
    batch_id: uuid.UUID,
) -> ProgressResponse:
    principal.assert_role("import:read")
    batch = load_batch_or_404(session, principal, batch_id)
    snapshot = tracker.get(batch.id)
    processed = int(batch.processed_rows or 0)
    total = int(batch.total_rows or 0)
    percent = int(batch.progress_percent or 0)
    phase = "idle"
    if batch.status == BatchStatus.PARSED.value:
        processed, total, percent, phase = total, total, 100, "parse"
    elif batch.status in {BatchStatus.DRY_RUN_READY.value, BatchStatus.DRY_RUN_FAILED.value}:
        processed, total, percent, phase = total, total, 100, "dry_run"
    elif batch.status == BatchStatus.COMMITTING.value:
        phase = "commit"
    elif batch.status == BatchStatus.COMMITTED.value:
        phase, percent = "commit", 100
    elif batch.status == BatchStatus.ROLLING_BACK.value:
        phase = "rollback"
    elif batch.status == BatchStatus.ROLLED_BACK.value:
        phase, percent = "rollback", 100
    elif batch.status == BatchStatus.CANCELLED.value:
        phase = "cancelled"
    if snapshot is not None and snapshot.token == batch.operation_token:
        processed = max(processed, snapshot.processed)
        total = snapshot.total or total
        percent = max(percent, snapshot.percent)
        if batch.status in _RUNNING_STATUSES:
            phase = snapshot.phase
    if total > 0 and percent < 100:
        percent = max(0, min(99, int(processed * 100 / total)))
    eta = None
    if snapshot is not None and snapshot.finished_at is None and snapshot.total > snapshot.processed > 0:
        import time

        elapsed = max(1e-6, time.monotonic() - snapshot.started_at)
        eta = int(elapsed / snapshot.processed * (snapshot.total - snapshot.processed))
    return ProgressResponse(
        id=str(batch.id),
        status=BatchStatus(batch.status),
        phase=phase,
        processed=processed,
        total=total,
        percent=percent,
        eta_seconds=eta,
        counts=_counts(batch),
        message=batch.message,
        updated_at=batch.updated_at,
    )


@router.post(
    "/{batch_id}/rollback",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RollbackResponse,
    summary="Roll back a committed batch",
    description="Queues the reversal of every row written by the commit. Only allowed for committed batches; reason is mandatory.",
)
def rollback_import(
    session: SessionDep,
    principal: PrincipalDep,
    service: ServiceDep,
    batch_id: uuid.UUID,
    payload: RollbackRequest,
    background: BackgroundTasks,
) -> Response:
    principal.assert_role("import:admin")
    batch = load_batch_or_404(session, principal, batch_id, for_update=True)
    service.start_rollback(session, principal, batch, reason=payload.reason.strip())
    body = RollbackResponse(**_summary(batch))
    # The worker re-reads the batch with SELECT ... FOR UPDATE, so this request
    # transaction must commit (and drop its row lock) before the job starts.
    session.commit()
    background.add_task(service.runner.on_request_end)
    return body


@router.post(
    "/{batch_id}/cancel",
    response_model=CancelResponse,
    summary="Cancel a batch",
    description="Only batches in parsed, dry_run_ready or dry_run_failed can be cancelled; anything else returns 409 INVALID_STATE.",
)
def cancel_import(
    session: SessionDep,
    principal: PrincipalDep,
    service: ServiceDep,
    batch_id: uuid.UUID,
    payload: CancelRequest | None = None,
) -> CancelResponse:
    principal.assert_role("import:write")
    batch = load_batch_or_404(session, principal, batch_id, for_update=True)
    service.cancel(session, principal, batch, reason=payload.reason if payload else None)
    session.flush()
    return CancelResponse(**_summary(batch))


@router.get(
    "/{batch_id}/report",
    response_model=ReportResponse,
    responses={
        200: {
            "description": "JSON report, or an XLSX workbook when format=xlsx.",
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/ReportResponse"}},
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {"schema": {"type": "string", "format": "binary"}},
            },
        }
    },
    summary="Download the import report",
    description="format=json returns the report document; format=xlsx streams a workbook with one sheet per section.",
)
def get_report(
    session: SessionDep,
    principal: PrincipalDep,
    batch_id: uuid.UUID,
    format: Annotated[
        Literal["json", "xlsx"],
        Query(description="json or xlsx."),
    ] = "json",
):
    principal.assert_role("import:read")
    batch = load_batch_or_404(session, principal, batch_id)
    sections = build_sections(
        {
            "source_type": batch.source_type,
            "status": batch.status,
            "file_name": batch.file_name,
            "total_rows": batch.total_rows,
            "create_count": batch.create_count,
            "update_count": batch.update_count,
            "skip_count": batch.skip_count,
            "error_count": batch.error_count,
            "warning_count": batch.warning_count,
            "committed_rows": batch.committed_rows,
            "rolled_back_rows": batch.rolled_back_rows,
        },
        repo.issue_summary(session, batch.id),
        repo.sheet_summary(session, batch.id),
        repo.sample_error_rows(session, batch.id),
    )
    generated_at = utcnow()
    if format == "json":
        return ReportResponse(
            batch=BatchSummary(**_summary(batch)),
            generated_at=generated_at,
            format=ReportFormat.JSON,
            filename=report_filename(str(batch.id), batch.source_type, batch.created_at, "json"),
            summary=_counts(batch),
            sections=[ReportSection(**section) for section in sections],
        )
    payload = render_xlsx(
        sections,
        {
            "batch_id": str(batch.id),
            "source_type": batch.source_type,
            "status": batch.status,
            "generated_at": generated_at.isoformat(),
            "file_name": batch.file_name,
        },
    )
    filename = report_filename(str(batch.id), batch.source_type, batch.created_at, "xlsx")
    return Response(
        content=payload,
        media_type=XLSX_CONTENT_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
