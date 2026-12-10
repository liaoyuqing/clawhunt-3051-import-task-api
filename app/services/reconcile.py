"""Row scoring: normalisation, validation, duplicate detection and diffing.

The reconciler is pure (no I/O). Callers pass the ``existing_index`` of the
target table, keyed by business key, so tests can exercise the rules without
a database and production can load it from the customer data service.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.enums import SEVERITY_RANK, RowAction, Severity
from app.services.schema_catalog import FieldSpec, SourceSchema, normalise_header

Problem = tuple[str, Severity, str | None, str]

PHONE_CLEAN = re.compile(r"[^0-9+]")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class RowDecision:
    row_number: int
    sheet_name: str
    business_key: str | None
    action: RowAction
    severity: Severity
    issue_codes: list[str]
    issues: list[dict[str, Any]]
    raw_data: dict[str, Any]
    mapped_data: dict[str, Any]
    diff: dict[str, Any]


@dataclass
class ReconcileOptions:
    allow_updates: bool = True
    max_error_ratio: float = 0.25


@dataclass
class ReconcileStats:
    create: int = 0
    update: int = 0
    skip: int = 0
    error: int = 0
    warning: int = 0
    codes: dict[str, int] = field(default_factory=dict)
    total: int = 0


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _to_text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _to_integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else None
    text = str(value).strip().replace(",", "").replace("\u00a0", "")
    try:
        parsed = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if parsed != parsed.to_integral_value():
        return None
    return int(parsed)


def _to_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for pattern in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def _to_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "是"}:
        return True
    if text in {"0", "false", "no", "n", "否"}:
        return False
    return None


def normalise_value(spec: FieldSpec, value: Any) -> tuple[Any, list[Problem]]:
    problems: list[Problem] = []
    if _blank(value):
        return None, problems
    if spec.kind == "integer":
        parsed = _to_integer(value)
        if parsed is None:
            problems.append(("INVALID_FORMAT", Severity.ERROR, spec.name, f"{spec.label} must be an integer."))
            return None, problems
        return parsed, problems
    if spec.kind == "date":
        parsed_date = _to_date(value)
        if parsed_date is None:
            problems.append(("INVALID_FORMAT", Severity.ERROR, spec.name, f"{spec.label} must be a date."))
            return None, problems
        return parsed_date.isoformat(), problems
    if spec.kind == "phone":
        cleaned = PHONE_CLEAN.sub("", _to_text(value))
        if len(cleaned.lstrip("+")) < 6:
            problems.append(("INVALID_PHONE", Severity.WARNING, spec.name, f"{spec.label} looks too short."))
        return cleaned, problems
    if spec.kind == "email":
        text = _to_text(value)
        if not EMAIL_RE.match(text):
            problems.append(("INVALID_EMAIL", Severity.ERROR, spec.name, f"{spec.label} is not a valid address."))
            return text, problems
        return text.lower(), problems
    if spec.kind == "boolean":
        parsed_bool = _to_bool(value)
        if parsed_bool is None:
            problems.append(("INVALID_FORMAT", Severity.ERROR, spec.name, f"{spec.label} must be a boolean."))
            return None, problems
        return parsed_bool, problems
    return _to_text(value), problems


def normalise_row(raw: dict[str, Any], mapping: dict[str, str], schema: SourceSchema) -> tuple[dict[str, Any], list[Problem]]:
    """Map raw cells to target fields and normalise each value."""
    column_lookup = {normalise_header(column): column for column in raw}
    mapped: dict[str, Any] = {}
    problems: list[Problem] = []
    for field_name, column in mapping.items():
        spec = schema.spec(field_name)
        if spec is None:
            continue
        actual_column = column_lookup.get(normalise_header(column))
        raw_value = raw.get(actual_column) if actual_column is not None else None
        value, value_problems = normalise_value(spec, raw_value)
        mapped[field_name] = value
        problems.extend(value_problems)
    for name in schema.required_fields:
        if _blank(mapped.get(name)):
            spec = schema.spec(name)
            label = spec.label if spec else name
            problems.append(("REQUIRED_MISSING", Severity.ERROR, name, f"{label} is required."))
    return mapped, problems


def _diff(existing: dict[str, Any], mapped: dict[str, Any], schema: SourceSchema) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for spec in schema.fields:
        after = mapped.get(spec.name)
        before = existing.get(spec.name)
        if after is None:
            continue
        if before is None or before != after:
            changes.append({"field": spec.name, "before": before, "after": after})
    return changes


def reconcile_rows(
    rows: list[tuple[int, dict[str, Any]]],
    mapping: dict[str, str],
    schema: SourceSchema,
    existing_index: dict[str, dict[str, Any]],
    sheet_name: str,
    options: ReconcileOptions | None = None,
) -> list[RowDecision]:
    """Score every row and decide create / update / skip / error.

    ``rows`` is a list of ``(row_number, raw_cells)`` pairs. Duplicate business
    keys inside the file mark every occurrence with ``DUPLICATE_IN_FILE``.
    """
    opts = options or ReconcileOptions()
    key_field = schema.business_key_field
    decisions: list[RowDecision] = []

    seen: dict[str, int] = {}
    created_in_file: dict[str, int] = {}
    for row_number, raw in rows:
        mapped, _ = normalise_row(raw, mapping, schema)
        key = mapped.get(key_field)
        if isinstance(key, str) and key:
            seen[key] = seen.get(key, 0) + 1

    for row_number, raw in rows:
        problems: list[Problem] = []
        mapped, value_problems = normalise_row(raw, mapping, schema)
        problems.extend(value_problems)
        key_value = mapped.get(key_field)
        key = str(key_value) if key_value not in (None, "") else None

        if key is not None and seen.get(key, 0) > 1:
            # A repeated business key is a data problem to review, not a reason to
            # drop the row: it stays importable once the duplicate is resolved, so
            # it is a warning (it only disables the row when validation already
            # failed, because any error turns the action into ERROR anyway).
            problems.append(("DUPLICATE_IN_FILE", Severity.WARNING, key_field, "Business key appears more than once in the file."))

        existing = existing_index.get(key) if key else None
        if key and existing is None:
            action = RowAction.CREATE
            changes = [
                {"field": spec.name, "before": None, "after": mapped.get(spec.name)}
                for spec in schema.fields
                if mapped.get(spec.name) is not None
            ]
            matched_by = None
        elif existing is not None:
            changes = _diff(existing, mapped, schema)
            if not opts.allow_updates:
                problems.append(("UPDATE_NOT_ALLOWED", Severity.ERROR, key_field, "Updates are disabled for this import."))
                action = RowAction.ERROR
            elif changes:
                action = RowAction.UPDATE
                if any(change["field"] in _GUARDED_FIELDS for change in changes):
                    problems.append((
                        "FIELD_CHANGE_REQUIRES_REVIEW",
                        Severity.WARNING,
                        next(change["field"] for change in changes if change["field"] in _GUARDED_FIELDS),
                        "Changing this field on an existing record needs a reviewer.",
                    ))
            else:
                action = RowAction.SKIP
                problems.append(("UNCHANGED", Severity.INFO, None, "Row matches the existing record."))
            matched_by = f"business_key:{key_field}"
        else:
            action = RowAction.ERROR
            changes = []
            matched_by = None

        has_error = any(problem[1] is Severity.ERROR for problem in problems)
        if has_error:
            action = RowAction.ERROR

        severity = Severity.INFO
        for problem in problems:
            if SEVERITY_RANK[problem[1]] > SEVERITY_RANK[severity]:
                severity = problem[1]

        issues = [
            {"code": code, "severity": level.value, "field": field_name, "message": message}
            for code, level, field_name, message in problems
        ]
        if action is RowAction.CREATE and key is not None:
            # One file cannot create the same record twice: the first occurrence wins
            # and later ones are skipped, which also keeps the commit free of unique
            # key violations on (org, site, source_type, business_key).
            first_row = created_in_file.get(key)
            if first_row is not None:
                action = RowAction.SKIP
                changes = []
                matched_by = None
                issues.append(
                    {
                        "code": "DUPLICATE_ROW_SKIPPED",
                        "severity": Severity.INFO.value,
                        "field": key_field,
                        "message": f"Row {first_row} already creates {key}; this later row is skipped.",
                    }
                )
            else:
                created_in_file[key] = row_number
        issue_codes = sorted({issue["code"] for issue in issues if issue["severity"] != Severity.INFO.value})
        decisions.append(
            RowDecision(
                row_number=row_number,
                sheet_name=sheet_name,
                business_key=key,
                action=action,
                severity=severity,
                issue_codes=issue_codes,
                issues=issues,
                raw_data=raw,
                mapped_data=mapped,
                diff={
                    "change_type": action.value,
                    "matched_by": matched_by,
                    "existing_id": existing.get("id") if existing else None,
                    "changes": changes if action is not RowAction.ERROR else [],
                },
            )
        )
    return decisions


_GUARDED_FIELDS = {"member_level", "contract_end"}


def summarise(decisions: list[RowDecision]) -> ReconcileStats:
    stats = ReconcileStats(total=len(decisions))
    for decision in decisions:
        if decision.action is RowAction.CREATE:
            stats.create += 1
        elif decision.action is RowAction.UPDATE:
            stats.update += 1
        elif decision.action is RowAction.SKIP:
            stats.skip += 1
        else:
            stats.error += 1
        if decision.severity is Severity.WARNING:
            stats.warning += 1
        for code in decision.issue_codes:
            stats.codes[code] = stats.codes.get(code, 0) + 1
    return stats


def error_ratio(stats: ReconcileStats) -> float:
    if stats.total <= 0:
        return 0.0
    return stats.error / stats.total
