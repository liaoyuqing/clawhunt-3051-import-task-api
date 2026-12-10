"""Request and response models for the import task endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.enums import BatchStatus, ReportFormat, RowAction, Severity, SourceType
from app.schemas.common import Page


class SheetInfo(BaseModel):
    """One worksheet discovered in an uploaded workbook."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Sheet name as it appears in the workbook.")
    index: int = Field(ge=0, description="0-based position of the sheet in the workbook.")
    header_row: int = Field(ge=1, description="1-based row number that holds the header.")
    columns: list[str] = Field(description="Column header names in workbook order.")
    data_row_count: int = Field(ge=0, description="Number of data rows below the header.")
    sample_rows: list[dict[str, Any]] = Field(
        default_factory=list, description="Up to three raw sample rows used for quick inspection."
    )


class ColumnMatch(BaseModel):
    """Result of matching one workbook column to a target field."""

    model_config = ConfigDict(extra="forbid")

    source_column: str = Field(description="Header text found in the workbook.")
    target_field: str | None = Field(default=None, description="Target field that was matched, if any.")
    confidence: float = Field(ge=0, le=1, description="0-1 confidence of the automatic match.")
    matched_by: str = Field(description="Strategy that produced the match: header_alias, header_normalised or manual.")
    required: bool = Field(description="Whether the target field is mandatory for the source type.")


class MappingPreview(BaseModel):
    """Automatic mapping result for the recommended sheet."""

    model_config = ConfigDict(extra="forbid")

    sheet_name: str = Field(description="Sheet the preview refers to.")
    matches: list[ColumnMatch] = Field(description="Per-column match results.")
    missing_required: list[str] = Field(description="Required target fields with no matched column.")
    unmapped_columns: list[str] = Field(description="Workbook columns not used by the mapping.")


class BatchCounts(BaseModel):
    """Aggregated row counters for a batch."""

    model_config = ConfigDict(extra="forbid")

    total_rows: int = Field(ge=0, description="Rows parsed from the file.")
    create: int = Field(ge=0, description="Rows that will create a new record.")
    update: int = Field(ge=0, description="Rows that will update an existing record.")
    skip: int = Field(ge=0, description="Rows that are unchanged and will be skipped.")
    error: int = Field(ge=0, description="Rows that cannot be imported.")
    warning: int = Field(ge=0, description="Rows carrying at least one warning issue.")
    processed: int = Field(ge=0, description="Rows already processed by the running job.")
    committed: int = Field(ge=0, description="Rows written by a commit.")
    rolled_back: int = Field(ge=0, description="Rows reverted by a rollback.")


class BatchSummary(BaseModel):
    """Compact batch representation used by list responses."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Batch id (UUID).")
    org_id: str = Field(description="Owning organization id.")
    site_id: str = Field(description="Owning site id.")
    source_type: SourceType = Field(description="Business object described by the file.")
    status: BatchStatus = Field(description="Current lifecycle status.")
    file_name: str = Field(description="Original file name.")
    file_size: int = Field(ge=0, description="File size in bytes.")
    total_rows: int = Field(ge=0, description="Rows parsed from the file.")
    counts: BatchCounts = Field(description="Row counters.")
    progress_percent: int = Field(ge=0, le=100, description="Coarse progress percentage.")
    message: str | None = Field(default=None, description="Last status message, if any.")
    created_at: datetime = Field(description="Creation timestamp (UTC).")
    created_by: str | None = Field(default=None, description="User that created the batch.")
    updated_at: datetime = Field(description="Last update timestamp (UTC).")
    committed_at: datetime | None = Field(default=None, description="Commit timestamp, if committed.")
    rolled_back_at: datetime | None = Field(default=None, description="Rollback timestamp, if rolled back.")


class BatchDetail(BatchSummary):
    """Full batch representation returned by detail and mutation endpoints."""

    file_checksum: str = Field(description="SHA-256 of the uploaded file.")
    sheets: list[SheetInfo] = Field(description="Sheets discovered in the workbook.")
    mapping_preview: list[MappingPreview] = Field(description="Automatic mapping preview per sheet.")
    selected_sheet: str | None = Field(default=None, description="Sheet selected for import.")
    column_mapping: dict[str, str] = Field(
        default_factory=dict, description="Effective workbook column to target field mapping."
    )
    mapping_revision: int = Field(ge=1, description="Number of times the mapping was confirmed.")
    unmatched_columns: list[str] = Field(
        default_factory=list, description="Required target fields still without a column."
    )
    skip_error_rows: bool = Field(description="Whether error rows were skipped at commit time.")
    rollback_reason: str | None = Field(default=None, description="Reason recorded for the last rollback.")
    finished_at: datetime | None = Field(default=None, description="Timestamp at which the last job finished.")


class CreateImportResponse(BatchDetail):
    """Response of the upload endpoint: the batch plus parse results."""

    parse_summary: "ParseSummary" = Field(description="Summary of what the parser found.")


class ParseSummary(BaseModel):
    """Short description of the parse outcome shown right after upload."""

    model_config = ConfigDict(extra="forbid")

    sheet_count: int = Field(ge=0, description="Number of sheets in the workbook.")
    selected_sheet: str = Field(description="Sheet chosen automatically as the import source.")
    rows_parsed: int = Field(ge=0, description="Data rows read from the selected sheet.")
    rows_stored: int = Field(ge=0, description="Rows persisted for preview (bounded by IMPORT_PARSE_PREVIEW_ROWS).")
    columns_matched: int = Field(ge=0, description="Columns that matched a target field.")
    columns_unmatched: int = Field(ge=0, description="Columns that did not match any target field.")
    missing_required: list[str] = Field(description="Required target fields without a column.")
    warnings: list[str] = Field(default_factory=list, description="Non blocking warnings raised during parsing.")


class SheetSelection(BaseModel):
    """Sheet chosen for the import."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128, description="Sheet name to import.")
    header_row: int = Field(default=1, ge=1, description="1-based header row inside the sheet.")


class MappingUpdateRequest(BaseModel):
    """Body of ``PUT /api/imports/{id}/mapping``."""

    model_config = ConfigDict(extra="forbid")

    sheet: SheetSelection | None = Field(default=None, description="Sheet to import; omit to keep the current one.")
    mapping_override: dict[str, str | None] = Field(
        default_factory=dict,
        description="Manual corrections keyed by target field; value is the workbook column or null to unmap.",
    )
    confirm: bool = Field(default=True, description="Confirm the mapping so the batch becomes ready for dry-run.")

    @field_validator("mapping_override")
    @classmethod
    def _check_keys(cls, value: dict[str, str | None]) -> dict[str, str | None]:
        for key, column in value.items():
            if not key or not key.strip():
                raise ValueError("mapping_override keys must be non-empty target field names")
            if column is not None and not column.strip():
                raise ValueError("mapping_override values must be a column name or null")
        return value


class MappingResponse(BaseModel):
    """Result of a mapping confirmation."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Batch id (UUID).")
    status: BatchStatus = Field(description="Batch status after the update.")
    revision: int = Field(ge=1, description="Mapping revision stored.")
    sheet: SheetInfo = Field(description="Selected sheet.")
    column_mapping: dict[str, str] = Field(description="Effective target field to workbook column mapping.")
    unmatched_columns: list[str] = Field(description="Required target fields still without a column.")
    rows_rescored: int = Field(ge=0, description="Preview rows re-scored with the new mapping.")
    updated_at: datetime = Field(description="Timestamp of the update (UTC).")


class DryRunPolicies(BaseModel):
    """Policies applied by the dry-run that produced this readiness."""

    model_config = ConfigDict(extra="forbid")

    allow_updates: bool = Field(description="Whether existing records may be updated.")
    duplicate_key: str = Field(description="Business key used to detect duplicates.")
    max_error_ratio: float = Field(ge=0, le=1, description="Share of error rows above which dry-run fails.")


class DryRunResponse(BaseModel):
    """Result of a completed dry-run."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Batch id (UUID).")
    status: BatchStatus = Field(description="dry_run_ready or dry_run_failed.")
    counts: BatchCounts = Field(description="Counters computed by the dry-run.")
    policies: DryRunPolicies = Field(description="Policies applied.")
    blockers: list[str] = Field(default_factory=list, description="Reasons the dry-run failed, if any.")
    finished_at: datetime | None = Field(default=None, description="Timestamp of completion (UTC).")


class RowIssue(BaseModel):
    """One validation issue attached to a row."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(description="Issue code, e.g. REQUIRED_MISSING or DUPLICATE_IN_FILE.")
    severity: Severity = Field(description="Severity of this issue.")
    field: str | None = Field(default=None, description="Target field the issue refers to.")
    message: str = Field(description="Human readable explanation.")


class RowDiffEntry(BaseModel):
    """Single field difference between the incoming and the existing record."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(description="Target field name.")
    before: Any = Field(default=None, description="Current value in the target system.")
    after: Any = Field(default=None, description="Value proposed by the file.")


class RowDiff(BaseModel):
    """Change set proposed for a row."""

    model_config = ConfigDict(extra="forbid")

    change_type: RowAction = Field(description="Kind of change proposed.")
    matched_by: str | None = Field(default=None, description="How the existing record was found, if any.")
    existing_id: str | None = Field(default=None, description="Identifier of the matched existing record.")
    changes: list[RowDiffEntry] = Field(default_factory=list, description="Field level differences.")


class ImportRowPreview(BaseModel):
    """One preview row with its reconciliation decision."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Row id (UUID).")
    row_number: int = Field(ge=1, description="1-based row number inside the sheet.")
    sheet_name: str = Field(description="Sheet the row was read from.")
    business_key: str | None = Field(default=None, description="Value of the business key column.")
    action: RowAction = Field(description="Proposed action for this row.")
    severity: Severity = Field(description="Worst severity of the row issues.")
    issue_codes: list[str] = Field(default_factory=list, description="Distinct issue codes on this row.")
    issues: list[RowIssue] = Field(default_factory=list, description="Issues raised for this row.")
    raw_data: dict[str, Any] = Field(default_factory=dict, description="Raw cell values keyed by header.")
    mapped_data: dict[str, Any] = Field(default_factory=dict, description="Normalised values keyed by target field.")
    diff: RowDiff = Field(description="Proposed change set.")
    committed: bool = Field(description="Whether the row has been written by a commit.")


class RowListResponse(Page[ImportRowPreview]):
    """Paginated row preview."""

    summary: BatchCounts = Field(description="Counters of the whole batch (not only the filtered slice).")


class CommitRequest(BaseModel):
    """Body of ``POST /api/imports/{id}/commit``."""

    model_config = ConfigDict(extra="forbid")

    skip_error_rows: bool = Field(
        default=False, description="Skip rows whose action is error instead of blocking the commit."
    )
    note: str | None = Field(default=None, max_length=500, description="Optional operator note stored with the batch.")


class RollbackRequest(BaseModel):
    """Body of ``POST /api/imports/{id}/rollback``."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=500, description="Mandatory justification for the rollback.")
    skip_error_rows: bool = Field(default=False, description="Kept for symmetry; rollback reverts committed rows only.")

    @model_validator(mode="after")
    def _reason_not_blank(self) -> "RollbackRequest":
        if not self.reason.strip():
            raise ValueError("reason must not be blank")
        return self


class CancelRequest(BaseModel):
    """Optional body of ``POST /api/imports/{id}/cancel``."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500, description="Optional note recorded with the cancellation.")
    skip_error_rows: bool | None = Field(
        default=None, description="Accepted for symmetry with commit; ignored by cancel.",
    )


class CancelResponse(BatchSummary):
    """Batch after it was cancelled."""


class CommitResponse(BatchSummary):
    """Batch after the commit job was scheduled."""


class RollbackResponse(BatchSummary):
    """Batch after the rollback job was scheduled."""


class ProgressResponse(BaseModel):
    """Polling payload of ``GET /api/imports/{id}/progress``."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Batch id (UUID).")
    status: BatchStatus = Field(description="Current lifecycle status.")
    phase: str = Field(description="Machine readable phase: parse, dry_run, commit, rollback or idle.")
    processed: int = Field(ge=0, description="Rows processed so far.")
    total: int = Field(ge=0, description="Rows to process in total.")
    percent: int = Field(ge=0, le=100, description="processed / total as an integer percentage.")
    eta_seconds: int | None = Field(default=None, description="Rough remaining time in seconds, when known.")
    counts: BatchCounts = Field(description="Row counters.")
    message: str | None = Field(default=None, description="Last status message.")
    updated_at: datetime = Field(description="Timestamp of the last persisted update (UTC).")


class ReportSection(BaseModel):
    """One report section (summary, issues by code, per sheet)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Section name.")
    values: list[dict[str, Any]] = Field(description="Rows of the section.")


class ReportResponse(BaseModel):
    """JSON body of ``GET /api/imports/{id}/report?format=json``."""

    model_config = ConfigDict(extra="forbid")

    batch: BatchSummary = Field(description="Batch the report describes.")
    generated_at: datetime = Field(description="Report generation timestamp (UTC).")
    format: ReportFormat = Field(description="Format of this payload.")
    filename: str = Field(description="File name that the same report would use when downloaded as xlsx.")
    summary: BatchCounts = Field(description="Row counters.")
    sections: list[ReportSection] = Field(description="Report sections.")


class RowListItem(BaseModel):
    """Row item type used inside :class:`RowListResponse`."""

    model_config = ConfigDict(extra="forbid")

    id: str


CreateImportResponse.model_rebuild()
