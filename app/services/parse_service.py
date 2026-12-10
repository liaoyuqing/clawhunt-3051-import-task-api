"""Workbook parsing and header mapping.

Supports ``.xlsx``/``.xlsm`` (openpyxl) and ``.csv`` (stdlib csv, UTF-8 with
optional BOM or GB18030 fallback). Parsing is intentionally defensive: a
broken file must produce a validation error, never a 500.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.errors import UnsupportedMediaTypeError, ValidationFailedError
from app.services.schema_catalog import FieldSpec, SourceSchema, normalise_header

ALLOWED_SUFFIXES = {".xlsx", ".xlsm", ".csv"}
PREVIEW_SAMPLE_ROWS = 3


@dataclass
class ParsedSheet:
    name: str
    index: int
    header_row: int
    headers: list[str]
    rows: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False

    @property
    def data_row_count(self) -> int:
        return len(self.rows)


@dataclass
class ColumnMatch:
    source_column: str
    target_field: str | None
    confidence: float
    matched_by: str
    required: bool


@dataclass
class MappingResult:
    sheet_name: str
    column_to_field: dict[str, str]
    field_to_column: dict[str, str]
    matches: list[ColumnMatch]
    missing_required: list[str]
    unmapped_columns: list[str]


def file_suffix(file_name: str) -> str:
    return Path(file_name or "").suffix.lower()


def ensure_supported(file_name: str) -> str:
    suffix = file_suffix(file_name)
    if suffix not in ALLOWED_SUFFIXES:
        raise UnsupportedMediaTypeError(
            "Only .xlsx, .xlsm and .csv files are accepted.",
            {"file_name": file_name, "allowed": sorted(ALLOWED_SUFFIXES)},
        )
    return suffix


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean_header(value: Any, position: int) -> str:
    if value is None:
        return f"column_{position + 1}"
    text = str(value).strip()
    return text if text else f"column_{position + 1}"


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValidationFailedError("The CSV file is not valid UTF-8 or GB18030 text.", {"encoding": "utf-8"})


def _xlsx_error_message(exc: Exception) -> str:
    return f"{type(exc).__name__}"


def parse_workbook(data: bytes, file_name: str, max_rows: int) -> list[ParsedSheet]:
    """Parse the upload into sheets of header-keyed row dictionaries."""
    suffix = ensure_supported(file_name)
    if not data:
        raise ValidationFailedError("The uploaded file is empty.", {"file_name": file_name})
    if suffix == ".csv":
        return [_parse_csv(data, max_rows)]
    return _parse_xlsx(data, max_rows)


def _parse_csv(data: bytes, max_rows: int) -> ParsedSheet:
    text = _decode_text(data)
    reader = csv.reader(io.StringIO(text))
    table = [row for row in reader]
    if not table:
        raise ValidationFailedError("The CSV file has no rows.", {"sheet": "csv"})
    headers = [_clean_header(value, index) for index, value in enumerate(table[0])]
    rows: list[dict[str, Any]] = []
    truncated = False
    for raw in table[1:]:
        if not any(str(cell).strip() for cell in raw if cell is not None):
            continue
        if len(rows) >= max_rows:
            truncated = True
            break
        rows.append({headers[i]: (raw[i] if i < len(raw) else None) for i in range(len(headers))})
    return ParsedSheet(name="csv", index=0, header_row=1, headers=headers, rows=rows, truncated=truncated)


def _parse_xlsx(data: bytes, max_rows: int) -> list[ParsedSheet]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise UnsupportedMediaTypeError(
            "xlsx support is not installed on this server; install the openpyxl dependency.",
            {"dependency": "openpyxl"},
        ) from exc
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise ValidationFailedError(
            "The workbook could not be opened; it may be corrupted or password protected.",
            {"reason": _xlsx_error_message(exc), "file_name": None},
        ) from exc

    sheets: list[ParsedSheet] = []
    try:
        for index, worksheet in enumerate(workbook.worksheets):
            header_row = 1
            headers: list[str] = []
            rows: list[dict[str, Any]] = []
            truncated = False
            for row_index, values in enumerate(worksheet.iter_rows(values_only=True), start=1):
                if not any(str(cell).strip() for cell in values if cell is not None):
                    continue
                if not headers:
                    headers = [_clean_header(value, position) for position, value in enumerate(values)]
                    header_row = row_index
                    continue
                if len(rows) >= max_rows:
                    truncated = True
                    break
                rows.append({headers[i]: (values[i] if i < len(values) else None) for i in range(len(headers))})
            if not headers:
                headers = []
            sheets.append(
                ParsedSheet(
                    name=worksheet.title,
                    index=index,
                    header_row=header_row,
                    headers=headers,
                    rows=rows,
                    truncated=truncated,
                )
            )
    finally:
        workbook.close()
    if not sheets:
        raise ValidationFailedError("The workbook contains no sheets.", {"file_name": None})
    return sheets


def _alias_lookup(schema: SourceSchema) -> dict[str, list[FieldSpec]]:
    lookup: dict[str, list[FieldSpec]] = {}
    for spec in schema.fields:
        for alias in spec.normalised_aliases:
            lookup.setdefault(alias, []).append(spec)
    return lookup


def _partial_containment(header: str, spec: FieldSpec) -> float:
    """Weak fallback: header contains (or is contained by) an alias."""
    if len(header) < 3:
        return 0.0
    for alias in spec.normalised_aliases:
        if len(alias) < 3:
            continue
        if alias in header or header in alias:
            return 0.55
    return 0.0


def match_columns(headers: list[str], schema: SourceSchema) -> MappingResult:
    """Match workbook headers to target fields without ever using a field twice."""
    lookup = _alias_lookup(schema)
    candidates: list[tuple[float, int, int, str, FieldSpec, str]] = []
    for column_index, header in enumerate(headers):
        normalised = normalise_header(header)
        exact = lookup.get(normalised, [])
        for field_index, spec in enumerate(schema.fields):
            if spec in exact:
                candidates.append((0.99, column_index, field_index, header, spec, "header_alias"))
                continue
            partial = _partial_containment(normalised, spec)
            if partial:
                candidates.append((partial, column_index, field_index, header, spec, "header_normalised"))
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))

    used_columns: set[int] = set()
    used_fields: set[str] = set()
    matches: list[ColumnMatch] = []
    column_to_field: dict[str, str] = {}
    for score, column_index, _field_index, header, spec, strategy in candidates:
        if column_index in used_columns or spec.name in used_fields:
            continue
        used_columns.add(column_index)
        used_fields.add(spec.name)
        column_to_field[header] = spec.name
        matches.append(ColumnMatch(header, spec.name, round(score, 2), strategy, spec.required))

    unmatched = [header for index, header in enumerate(headers) if index not in used_columns]
    for header in unmatched:
        matches.append(ColumnMatch(header, None, 0.0, "unmatched", False))

    field_to_column = {field_name: column for column, field_name in column_to_field.items()}
    missing_required = [name for name in schema.required_fields if name not in field_to_column]
    return MappingResult(
        sheet_name="",
        column_to_field=column_to_field,
        field_to_column=field_to_column,
        matches=sorted(matches, key=lambda item: headers.index(item.source_column)),
        missing_required=missing_required,
        unmapped_columns=unmatched,
    )


def apply_override(
    base: MappingResult, headers: list[str], schema: SourceSchema, override: dict[str, str | None]
) -> MappingResult:
    """Apply manual ``{target_field: column}`` corrections on top of the automatic match."""
    header_lookup = {normalise_header(header): header for header in headers}
    field_to_column = dict(base.field_to_column)
    for field_name, column in override.items():
        spec = schema.spec(field_name)
        if spec is None:
            raise ValidationFailedError(
                f"Unknown target field {field_name!r} for this source type.",
                {"field": field_name, "allowed": schema.field_names},
            )
        if column is None:
            field_to_column.pop(field_name, None)
            continue
        resolved = header_lookup.get(normalise_header(column))
        if resolved is None:
            raise ValidationFailedError(
                f"Column {column!r} does not exist in the selected sheet.",
                {"field": field_name, "column": column, "available_columns": headers},
            )
        field_to_column[field_name] = resolved

    column_to_field: dict[str, str] = {}
    for field_name, column in field_to_column.items():
        previous = column_to_field.get(column)
        if previous is not None and previous != field_name:
            raise ValidationFailedError(
                "The same column cannot feed two target fields; unmap one of them first.",
                {"column": column, "fields": [previous, field_name]},
            )
        column_to_field[column] = field_name

    matches: list[ColumnMatch] = []
    for header in headers:
        field_name = column_to_field.get(header)
        if field_name is None:
            matches.append(ColumnMatch(header, None, 0.0, "unmatched", False))
            continue
        spec = schema.spec(field_name)
        manual = field_name in override
        matches.append(
            ColumnMatch(
                header,
                field_name,
                1.0 if manual else 0.99,
                "manual" if manual else "header_alias",
                bool(spec and spec.required),
            )
        )
    unmapped = [header for header in headers if header not in column_to_field]
    missing_required = [name for name in schema.required_fields if name not in field_to_column]
    return MappingResult(
        sheet_name=base.sheet_name,
        column_to_field=column_to_field,
        field_to_column=field_to_column,
        matches=matches,
        missing_required=missing_required,
        unmapped_columns=unmapped,
    )


def select_sheet(sheets: list[ParsedSheet], schema: SourceSchema) -> ParsedSheet:
    """Pick the sheet with the best header coverage (ties broken by row count)."""
    best: tuple[float, int, ParsedSheet] | None = None
    for sheet in sheets:
        if not sheet.headers:
            continue
        result = match_columns(sheet.headers, schema)
        coverage = len(result.column_to_field) / max(1, len(schema.fields))
        score = coverage - 0.05 * len(result.missing_required)
        key = (score, sheet.data_row_count)
        if best is None or key > (best[0], best[1]):
            best = (score, sheet.data_row_count, sheet)
    if best is None:
        raise ValidationFailedError(
            "No sheet in the workbook has a usable header row.",
            {"sheets": [sheet.name for sheet in sheets]},
        )
    return best[2]


def find_sheet(sheets: list[ParsedSheet], name: str) -> ParsedSheet:
    for sheet in sheets:
        if sheet.name == name:
            return sheet
    raise ValidationFailedError(
        f"Sheet {name!r} does not exist in this file.",
        {"sheet": name, "available": [sheet.name for sheet in sheets]},
    )


ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
