"""GET /api/imports/{id}/report: JSON and XLSX downloads."""

import io
import re
import uuid
import zipfile

from app.services.report import XLSX_CONTENT_TYPE


def test_json_report_describes_the_batch(client, created_batch: dict) -> None:
    response = client.get(f"/api/imports/{created_batch['id']}/report", params={"format": "json"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert body["format"] == "json"
    assert body["filename"].endswith(".json")
    assert body["batch"]["id"] == created_batch["id"]
    assert body["summary"]["total_rows"] == 8
    names = [section["name"] for section in body["sections"]]
    assert names == ["summary", "issues", "sheets", "error_rows"]


def test_json_report_is_the_default_format(client, created_batch: dict) -> None:
    default = client.get(f"/api/imports/{created_batch['id']}/report").json()
    assert default["format"] == "json"


def test_xlsx_report_has_correct_content_type_and_filename(client, created_batch: dict) -> None:
    """Acceptance criterion 4: format=xlsx returns the workbook media type and a file name."""
    response = client.get(f"/api/imports/{created_batch['id']}/report", params={"format": "xlsx"})
    assert response.status_code == 200
    assert response.headers["content-type"] == XLSX_CONTENT_TYPE
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="import-report-member_company-')
    match = re.search(r'filename="([^"]+)"', disposition)
    assert match is not None
    filename = match.group(1)
    assert filename.endswith(".xlsx")
    assert created_batch["id"] in filename
    assert "\\" not in filename and "/" not in filename


def test_xlsx_report_is_a_valid_workbook_with_all_sections(client, created_batch: dict) -> None:
    response = client.get(f"/api/imports/{created_batch['id']}/report", params={"format": "xlsx"})
    payload = response.content
    assert payload[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = archive.namelist()
    assert "xl/workbook.xml" in names

    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(payload))
    assert set(workbook.sheetnames) == {"batch", "summary", "issues", "sheets", "error_rows"}
    summary = workbook["summary"]
    metrics = {row[0]: row[1] for row in summary.iter_rows(min_row=2, values_only=True)}
    assert metrics["total_rows"] == 8
    assert metrics["error"] == 2
    assert workbook["error_rows"].max_row == 3


def test_xlsx_report_neutralises_formula_injection(client, site_id: str) -> None:
    from tests.conftest import COMPANY_HEADERS, build_csv

    rows = [
        COMPANY_HEADERS,
        ["MB-2001", "=cmd|calc", "Industry", "Region", "", "", "", "", "", "", 1000],
    ]
    batch = client.post(
        "/api/imports",
        files={"file": ("formula.csv", build_csv(rows), "text/csv")},
        data={"source_type": "member_company", "site_id": site_id},
    ).json()
    response = client.get(f"/api/imports/{batch['id']}/report", params={"format": "xlsx"})
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(response.content))
    values = [cell for row in workbook["sheets"].iter_rows(values_only=True) for cell in row]
    assert all(not (isinstance(value, str) and value.startswith("=cmd")) for value in values)


def test_report_rejects_unknown_format(client, created_batch: dict) -> None:
    response = client.get(f"/api/imports/{created_batch['id']}/report", params={"format": "pdf"})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_report_of_missing_batch_returns_404(client) -> None:
    response = client.get(f"/api/imports/{uuid.uuid4()}/report")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_report_after_rollback_records_rolled_back_rows(client, created_batch: dict) -> None:
    client.post(f"/api/imports/{created_batch['id']}/dry-run")
    client.post(f"/api/imports/{created_batch['id']}/commit", json={"skip_error_rows": True})
    client.post(f"/api/imports/{created_batch['id']}/rollback", json={"reason": "Test rollback"})
    body = client.get(f"/api/imports/{created_batch['id']}/report").json()
    assert body["batch"]["status"] == "rolled_back"
    assert body["summary"]["rolled_back"] == 5
    summary = {row["metric"]: row["value"] for row in body["sections"][0]["values"]}
    assert summary["status"] == "rolled_back"
