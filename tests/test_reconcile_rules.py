"""Unit tests for the row scoring and header matching rules (no database)."""

from __future__ import annotations

from app.core.enums import RowAction, Severity, SourceType
from app.services.parse_service import apply_override, match_columns, normalise_header
from app.services.reconcile import ReconcileOptions, reconcile_rows, summarise
from app.services.schema_catalog import get_schema

SCHEMA = get_schema(SourceType.MEMBER_COMPANY)


def test_normalise_header_folds_case_space_and_punctuation() -> None:
    assert normalise_header(" Enterprise Code ") == "enterprisecode"
    assert normalise_header("Enterprise  name") == "enterprisename"
    assert normalise_header("Enterprise-Code_1") == "enterprisecode1"


def test_match_columns_never_maps_one_field_twice() -> None:
    result = match_columns(["code", "Code", "name"], SCHEMA)
    values = list(result.column_to_field.values())
    assert values.count("company_code") == 1
    assert result.column_to_field["code"] == "company_code"
    assert "Code" in result.unmapped_columns


def test_match_columns_reports_missing_required_fields() -> None:
    result = match_columns(["Industry", "Region"], SCHEMA)
    assert set(result.missing_required) == {"company_code", "company_name"}


def test_apply_override_can_remap_a_field() -> None:
    headers = ["Enterprise code", "Enterprise name", "Legacy ref"]
    base = match_columns(headers, SCHEMA)
    assert base.field_to_column["company_code"] == "Enterprise code"
    custom = apply_override(base, headers, SCHEMA, {"company_code": "Legacy ref"})
    assert custom.field_to_column["company_code"] == "Legacy ref"
    assert custom.field_to_column["company_name"] == "Enterprise name"
    assert "Enterprise code" in custom.unmapped_columns
    assert custom.missing_required == []


def test_duplicate_business_keys_mark_every_occurrence() -> None:
    rows = [
        (1, {"Enterprise code": "MB-1", "Enterprise name": "Alpha"}),
        (2, {"Enterprise code": "MB-1", "Enterprise name": "Alpha"}),
    ]
    mapping = {"company_code": "Enterprise code", "company_name": "Enterprise name"}
    decisions = reconcile_rows(rows, mapping, SCHEMA, {}, "s")
    # The first occurrence creates the record; the later one is skipped instead of
    # being written twice, and both carry the duplicate warning for the reviewer.
    assert [d.action for d in decisions] == [RowAction.CREATE, RowAction.SKIP]
    assert all("DUPLICATE_IN_FILE" in d.issue_codes for d in decisions)
    assert any(issue["code"] == "DUPLICATE_ROW_SKIPPED" for issue in decisions[1].issues)


def test_update_and_skip_decisions_compare_against_existing() -> None:
    existing = {
        "MB-7": {"id": "x-1", "company_code": "MB-7", "company_name": "Gamma", "industry": "Media"},
        "MB-8": {"id": "x-2", "company_code": "MB-8", "company_name": "Delta", "industry": "Media"},
    }
    rows = [
        (1, {"Enterprise code": "MB-7", "Enterprise name": "Gamma", "Industry": "Media"}),
        (2, {"Enterprise code": "MB-8", "Enterprise name": "Delta Ltd", "Industry": "Media"}),
    ]
    mapping = {"company_code": "Enterprise code", "company_name": "Enterprise name", "industry": "Industry"}
    decisions = reconcile_rows(rows, mapping, SCHEMA, existing, "s")
    assert decisions[0].action is RowAction.SKIP
    assert decisions[0].severity is Severity.INFO
    assert decisions[1].action is RowAction.UPDATE
    assert decisions[1].diff["existing_id"] == "x-2"
    assert decisions[1].diff["changes"] == [{"field": "company_name", "before": "Delta", "after": "Delta Ltd"}]


def test_updates_can_be_disabled() -> None:
    existing = {"MB-7": {"id": "x-1", "company_code": "MB-7", "company_name": "Gamma"}}
    rows = [(1, {"Enterprise code": "MB-7", "Enterprise name": "Gamma Ltd"})]
    mapping = {"company_code": "Enterprise code", "company_name": "Enterprise name"}
    decisions = reconcile_rows(rows, mapping, SCHEMA, existing, "s", ReconcileOptions(allow_updates=False))
    assert decisions[0].action is RowAction.ERROR
    assert "UPDATE_NOT_ALLOWED" in decisions[0].issue_codes


def test_summarise_counts_every_action_and_code() -> None:
    rows = [
        (1, {"Enterprise code": "MB-1", "Enterprise name": "Alpha"}),
        (2, {"Enterprise code": "", "Enterprise name": "Beta"}),
    ]
    mapping = {"company_code": "Enterprise code", "company_name": "Enterprise name"}
    decisions = reconcile_rows(rows, mapping, SCHEMA, {}, "s")
    stats = summarise(decisions)
    assert (stats.create, stats.error, stats.total) == (1, 1, 2)
    assert stats.codes["REQUIRED_MISSING"] == 1


def test_invalid_amount_is_an_error_and_amounts_stay_integer_cents() -> None:
    rows = [
        (1, {"Enterprise code": "MB-2", "Enterprise name": "Beta", "Annual fee": "12,800.00"}),
        (2, {"Enterprise code": "MB-3", "Enterprise name": "Gamma", "Annual fee": "12.5"}),
    ]
    mapping = {"company_code": "Enterprise code", "company_name": "Enterprise name", "annual_fee_cents": "Annual fee"}
    decisions = reconcile_rows(rows, mapping, SCHEMA, {}, "s")
    assert decisions[0].mapped_data["annual_fee_cents"] == 12800
    assert isinstance(decisions[0].mapped_data["annual_fee_cents"], int)
    assert decisions[1].action is RowAction.ERROR
    assert "INVALID_FORMAT" in decisions[1].issue_codes
