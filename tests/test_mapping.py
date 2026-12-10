"""PUT /api/imports/{id}/mapping: sheet selection and mapping override."""

import uuid

from tests.conftest import upload


def test_mapping_override_maps_an_extra_column(client, created_batch: dict) -> None:
    response = client.put(
        f"/api/imports/{created_batch['id']}/mapping",
        json={"mapping_override": {"room_no": "Room number"}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == created_batch["id"]
    assert body["status"] == "parsed"
    assert body["revision"] == 2
    assert body["column_mapping"]["room_no"] == "Room number"
    assert body["unmatched_columns"] == []
    assert body["rows_rescored"] == 8
    detail = client.get(f"/api/imports/{created_batch['id']}").json()
    assert detail["mapping_revision"] == 2
    assert detail["column_mapping"]["room_no"] == "Room number"


def test_mapping_can_unmap_a_field_and_reports_it_as_missing(client, created_batch: dict) -> None:
    response = client.put(
        f"/api/imports/{created_batch['id']}/mapping",
        json={"mapping_override": {"company_name": None}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "company_name" not in body["column_mapping"]
    assert body["unmatched_columns"] == ["company_name"]


def test_mapping_rejects_unknown_target_field(client, created_batch: dict) -> None:
    response = client.put(
        f"/api/imports/{created_batch['id']}/mapping",
        json={"mapping_override": {"not_a_field": "Industry"}},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mapping_rejects_unknown_column(client, created_batch: dict) -> None:
    response = client.put(
        f"/api/imports/{created_batch['id']}/mapping",
        json={"mapping_override": {"region": "Nonexistent column"}},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["detail"]["column"] == "Nonexistent column"


def test_mapping_rejects_two_fields_on_one_column(client, created_batch: dict) -> None:
    response = client.put(
        f"/api/imports/{created_batch['id']}/mapping",
        json={"mapping_override": {"room_no": "Enterprise code"}},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mapping_can_switch_the_selected_sheet(client, site_id: str) -> None:
    from tests.conftest import build_csv

    workbook = build_csv([["code", "name"], ["MB-9", "Sample Holdings"]])
    batch = upload(client, workbook, site_id=site_id, name="single.csv")
    response = client.put(
        f"/api/imports/{batch['id']}/mapping",
        json={"sheet": {"name": "csv", "header_row": 1}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["sheet"]["name"] == "csv"
    assert response.json()["rows_rescored"] == 1


def test_mapping_on_unknown_sheet_returns_validation_error(client, created_batch: dict) -> None:
    response = client.put(
        f"/api/imports/{created_batch['id']}/mapping",
        json={"sheet": {"name": "Absent"}},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mapping_on_missing_batch_returns_404(client) -> None:
    response = client.put(
        f"/api/imports/{uuid.uuid4()}/mapping",
        json={"mapping_override": {}},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_mapping_is_rejected_after_cancel(client, created_batch: dict) -> None:
    cancelled = client.post(f"/api/imports/{created_batch['id']}/cancel")
    assert cancelled.status_code == 200
    response = client.put(
        f"/api/imports/{created_batch['id']}/mapping",
        json={"mapping_override": {}},
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "INVALID_STATE"
    assert body["detail"]["current_status"] == "cancelled"
