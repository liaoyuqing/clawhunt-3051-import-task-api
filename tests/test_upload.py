"""POST /api/imports and GET /api/imports/{id}: upload, parse and inspect."""

from __future__ import annotations

import uuid

from tests.conftest import COMPANY_HEADERS, build_csv, company_rows, upload


def test_upload_persists_the_file_checksum_in_the_batch(created_batch: dict) -> None:
    assert len(created_batch["file_checksum"]) == 64
    assert int(created_batch["file_checksum"], 16) >= 0


def test_upload_returns_batch_sheets_and_column_matching(created_batch: dict) -> None:
    assert created_batch["status"] == "parsed"
    assert created_batch["source_type"] == "member_company"
    assert created_batch["file_name"] == "members.xlsx"
    sheet_names = [sheet["name"] for sheet in created_batch["sheets"]]
    assert sheet_names == ["Notes", "Members"]
    members = next(sheet for sheet in created_batch["sheets"] if sheet["name"] == "Members")
    assert members["columns"] == COMPANY_HEADERS
    assert members["data_row_count"] == 8
    assert created_batch["selected_sheet"] == "Members"
    preview = created_batch["mapping_preview"][0]
    matched = {match["target_field"]: match["source_column"] for match in preview["matches"] if match["target_field"]}
    assert matched["company_code"] == "Enterprise code"
    assert matched["company_name"] == "Enterprise name"
    assert matched["annual_fee_cents"] == "Annual fee"
    assert matched["contact_name"] == "Contact"
    assert matched["contract_start"] == "Start date"
    assert "Industry" not in preview["unmapped_columns"]
    assert preview["missing_required"] == []


def test_upload_counts_rows_by_action(created_batch: dict) -> None:
    counts = created_batch["counts"]
    assert counts["total_rows"] == 8
    assert counts["create"] == 5
    assert counts["error"] == 2
    assert counts["warning"] == 3
    assert counts["committed"] == 0
    assert created_batch["parse_summary"]["sheet_count"] == 2
    assert created_batch["parse_summary"]["columns_matched"] == 11


def test_upload_without_site_id_returns_validation_envelope(client) -> None:
    response = client.post(
        "/api/imports",
        files={"file": ("members.xlsx", b"PK", "application/octet-stream")},
        data={"source_type": "member_company"},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert any("site_id" in error["loc"] for error in body["detail"]["errors"])


def test_upload_with_unknown_source_type_returns_validation_envelope(client, site_id: str, company_workbook: bytes) -> None:
    response = client.post(
        "/api/imports",
        files={"file": ("members.xlsx", company_workbook, "application/octet-stream")},
        data={"source_type": "unknown_kind", "site_id": site_id},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_upload_with_unsupported_extension_returns_415(client, site_id: str) -> None:
    response = client.post(
        "/api/imports",
        files={"file": ("members.pdf", b"%PDF-1.4", "application/pdf")},
        data={"source_type": "member_company", "site_id": site_id},
    )
    assert response.status_code == 415
    assert response.json()["code"] == "UNSUPPORTED_MEDIA_TYPE"


def test_upload_with_corrupted_workbook_returns_validation_error(client, site_id: str) -> None:
    response = client.post(
        "/api/imports",
        files={"file": ("broken.xlsx", b"not-a-zip-archive", "application/octet-stream")},
        data={"source_type": "member_company", "site_id": site_id},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_upload_outside_the_site_scope_returns_403(client) -> None:
    response = client.post(
        "/api/imports",
        files={"file": ("members.xlsx", b"PK", "application/octet-stream")},
        data={"source_type": "member_company", "site_id": str(uuid.uuid4())},
    )
    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "FORBIDDEN"
    assert "site_id" in body["detail"]


def test_csv_upload_is_supported(client, site_id: str) -> None:
    rows = company_rows()
    payload = build_csv([[str(cell) if not hasattr(cell, "isoformat") else cell.isoformat() for cell in row] for row in rows])
    response = client.post(
        "/api/imports",
        files={"file": ("members.csv", payload, "text/csv")},
        data={"source_type": "member_company", "site_id": site_id},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["selected_sheet"] == "csv"
    assert body["counts"]["total_rows"] == 8
    assert body["counts"]["create"] == 5


def test_get_batch_returns_detail_and_counts(client, created_batch: dict) -> None:
    response = client.get(f"/api/imports/{created_batch['id']}")
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == created_batch["id"]
    assert body["column_mapping"]["company_code"] == "Enterprise code"
    assert body["mapping_revision"] == 1
    assert body["sheets"][1]["name"] == "Members"
    assert body["counts"]["total_rows"] == 8


def test_get_missing_batch_returns_404_envelope(client) -> None:
    response = client.get(f"/api/imports/{uuid.uuid4()}")
    assert response.status_code == 404
    body = response.json()
    assert set(body) == {"code", "message", "detail"}
    assert body["code"] == "NOT_FOUND"


def test_get_batch_with_malformed_id_returns_422_envelope(client) -> None:
    response = client.get("/api/imports/not-a-uuid")
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_list_filters_by_source_type_and_status(client, created_batch: dict) -> None:
    by_source = client.get("/api/imports", params={"source_type": "member_company", "page_size": 100})
    assert by_source.status_code == 200
    body = by_source.json()
    assert body["total"] >= 1
    assert all(item["source_type"] == "member_company" for item in body["items"])
    assert created_batch["id"] in {item["id"] for item in body["items"]}

    by_status = client.get("/api/imports", params={"status": "parsed", "page_size": 100})
    assert by_status.status_code == 200
    assert all(item["status"] == "parsed" for item in by_status.json()["items"])

    other_source = client.get("/api/imports", params={"source_type": "resource_asset"})
    assert all(item["source_type"] == "resource_asset" for item in other_source.json()["items"])


def test_list_filters_by_creation_window(client, created_batch: dict) -> None:
    window = client.get(
        "/api/imports",
        params={"created_from": "2000-01-01T00:00:00Z", "created_to": "2999-01-01T00:00:00Z"},
    )
    assert window.status_code == 200
    assert created_batch["id"] in {item["id"] for item in window.json()["items"]}
    empty = client.get(
        "/api/imports",
        params={"created_from": "2999-01-02T00:00:00Z"},
    )
    assert empty.status_code == 200
    assert empty.json()["total"] == 0


def test_list_rejects_inverted_window(client) -> None:
    response = client.get(
        "/api/imports",
        params={"created_from": "2026-05-01T00:00:00Z", "created_to": "2026-01-01T00:00:00Z"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_list_paginates_and_caps_page_size(client, created_batch: dict) -> None:
    first = client.get("/api/imports", params={"page": 1, "page_size": 2})
    assert first.status_code == 200
    body = first.json()
    assert body["page"] == 1 and body["page_size"] == 2
    assert len(body["items"]) <= 2
    assert body["total_pages"] >= 1
    too_big = client.get("/api/imports", params={"page_size": 101})
    assert too_big.status_code == 422
    assert too_big.json()["code"] == "VALIDATION_ERROR"


def test_upload_records_are_scoped_to_the_site(client, company_workbook: bytes) -> None:
    from app.deps.identity import STUB_SECOND_SITE_ID

    second = upload(client, company_workbook, site_id=str(STUB_SECOND_SITE_ID))
    assert second["site_id"] == str(STUB_SECOND_SITE_ID)
    listed = client.get("/api/imports", params={"page_size": 100}).json()["items"]
    sites = {item["site_id"] for item in listed}
    assert {str(STUB_SECOND_SITE_ID)}.issubset(sites)
