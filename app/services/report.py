"""Report rendering for the download endpoint (JSON and XLSX)."""

from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import Any

XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FORMULA_PREFIXES = ("=", "+", "-", "@")


def report_filename(batch_id: str, source_type: str, created_at: datetime, extension: str) -> str:
    """Deterministic, path-free file name such as ``import-report-<source>-<id>-<date>.xlsx``.

    Only alphanumerics, ``-`` and ``_`` survive, so ``Content-Disposition`` stays
    a plain token and can never carry a user supplied path.
    """
    stamp = created_at.astimezone(timezone.utc).strftime("%Y%m%d")
    safe_source = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(source_type))
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(batch_id))
    return f"import-report-{safe_source}-{safe_id}-{stamp}.{extension}"


def build_sections(
    batch_row: dict[str, Any],
    issue_summary: list[dict[str, Any]],
    sheet_summary: list[dict[str, Any]],
    sample_error_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Assemble the four report sections shared by the JSON and XLSX output."""
    return [
        {
            "name": "summary",
            "values": [
                {"metric": "source_type", "value": str(batch_row["source_type"])},
                {"metric": "status", "value": str(batch_row["status"])},
                {"metric": "file_name", "value": str(batch_row["file_name"])},
                {"metric": "total_rows", "value": batch_row["total_rows"]},
                {"metric": "create", "value": batch_row["create_count"]},
                {"metric": "update", "value": batch_row["update_count"]},
                {"metric": "skip", "value": batch_row["skip_count"]},
                {"metric": "error", "value": batch_row["error_count"]},
                {"metric": "warning", "value": batch_row["warning_count"]},
                {"metric": "committed", "value": batch_row["committed_rows"]},
                {"metric": "rolled_back", "value": batch_row["rolled_back_rows"]},
            ],
        },
        {"name": "issues", "values": issue_summary},
        {"name": "sheets", "values": sheet_summary},
        {"name": "error_rows", "values": sample_error_rows},
    ]


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (list, dict, tuple)):
        return str(value)
    return value


def _safe_cell(value: Any) -> Any:
    """Neutralise spreadsheet formula injection coming from uploaded cells."""
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return chr(39) + value
    return value


def render_xlsx(sections: list[dict[str, Any]], meta: dict[str, Any]) -> bytes:
    """Render the report sections into one workbook (one sheet per section).

    Every string cell is defused against spreadsheet formula injection before
    it is written, because cell values originate from uploaded files.
    """
    from openpyxl import Workbook

    workbook = Workbook()
    info = workbook.active
    info.title = "batch"
    info.append(["key", "value"])
    for key, value in meta.items():
        info.append([_safe_cell(key), _safe_cell(_jsonable(value))])

    for section in sections:
        worksheet = workbook.create_sheet(str(section["name"])[:31])
        values = section.get("values") or []
        if values:
            keys: list[str] = []
            for row in values:
                for key in row:
                    if key not in keys:
                        keys.append(key)
            worksheet.append([_safe_cell(key) for key in keys])
            for row in values:
                worksheet.append([_safe_cell(_jsonable(row.get(key))) for key in keys])
        else:
            worksheet.append(["no data"])

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
