"""Enumerations shared by the API layer, services and persistence."""

from __future__ import annotations

from enum import Enum


class SourceType(str, Enum):
    """Business object described by an uploaded file."""

    MEMBER_COMPANY = "member_company"
    MEMBER_CONTACT = "member_contact"
    RESOURCE_ASSET = "resource_asset"


class BatchStatus(str, Enum):
    """Lifecycle of an import batch.

    ``parsed -> dry_run_ready | dry_run_failed``; ``dry_run_ready -> committing ->
    committed``; ``committed -> rolling_back -> rolled_back``. ``cancel`` is only
    legal while the batch sits in ``parsed``, ``dry_run_ready`` or ``dry_run_failed``.
    """

    PARSED = "parsed"
    DRY_RUN_READY = "dry_run_ready"
    DRY_RUN_FAILED = "dry_run_failed"
    COMMITTING = "committing"
    COMMITTED = "committed"
    ROLLING_BACK = "rolling_back"
    ROLLED_BACK = "rolled_back"
    CANCELLED = "cancelled"
    FAILED = "failed"


CANCELLABLE_STATUSES: frozenset[BatchStatus] = frozenset(
    {BatchStatus.PARSED, BatchStatus.DRY_RUN_READY, BatchStatus.DRY_RUN_FAILED}
)

TERMINAL_STATUSES: frozenset[BatchStatus] = frozenset(
    {BatchStatus.COMMITTED, BatchStatus.ROLLED_BACK, BatchStatus.CANCELLED, BatchStatus.FAILED}
)


class RowAction(str, Enum):
    """What reconciliation will do with a single row."""

    CREATE = "create"
    UPDATE = "update"
    SKIP = "skip"
    ERROR = "error"


class Severity(str, Enum):
    """Worst severity observed on a row."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


SEVERITY_RANK = {Severity.INFO: 0, Severity.WARNING: 1, Severity.ERROR: 2}


class ReportFormat(str, Enum):
    """Download format accepted by the report endpoint."""

    JSON = "json"
    XLSX = "xlsx"
