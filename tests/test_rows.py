"""GET /api/imports/{id}/rows: preview, filters, diff and issues."""

def test_rows_are_paginated_with_summary(client, created_batch: dict) -> None:
    response = client.get(f"/api/imports/{created_batch['id']}/rows", params={"page_size": 3})
    assert response.status_code == 200
    body = response.json()
    assert body["page_size"] == 3
    assert body["total"] == 8
    assert body["total_pages"] == 3
    assert len(body["items"]) == 3
    assert body["summary"]["total_rows"] == 8
    assert [item["row_number"] for item in body["items"]] == [1, 2, 3]


def test_rows_filter_action_error_returns_only_error_rows(client, created_batch: dict) -> None:
    """Acceptance criterion 3: action=error returns error rows only."""
    response = client.get(f"/api/imports/{created_batch['id']}/rows", params={"action": "error", "page_size": 100})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert all(item["action"] == "error" for item in body["items"])
    assert all(item["severity"] == "error" for item in body["items"])
    assert {item["row_number"] for item in body["items"]} == {5, 6}


def test_rows_filter_action_create_returns_only_create_rows(client, created_batch: dict) -> None:
    body = client.get(
        f"/api/imports/{created_batch['id']}/rows", params={"action": "create", "page_size": 100}
    ).json()
    assert body["total"] == 5
    assert {item["business_key"] for item in body["items"]} == {"MB-1001", "MB-1002", "MB-1003", "MB-1004", "MB-1007"}
    assert all(item["action"] == "create" for item in body["items"])
    assert all(item["diff"]["change_type"] == "create" for item in body["items"])


def test_rows_carry_issue_codes_and_messages(client, created_batch: dict) -> None:
    body = client.get(f"/api/imports/{created_batch['id']}/rows", params={"page_size": 100}).json()
    by_row = {item["row_number"]: item for item in body["items"]}
    assert by_row[5]["issue_codes"] == ["REQUIRED_MISSING"]
    assert by_row[5]["issues"][0]["field"] == "company_code"
    assert by_row[6]["issue_codes"] == ["REQUIRED_MISSING"]
    assert by_row[6]["issues"][0]["field"] == "company_name"
    assert "DUPLICATE_IN_FILE" in by_row[7]["issue_codes"]
    assert by_row[7]["action"] == "skip"
    assert by_row[8]["issue_codes"] == ["INVALID_PHONE"]
    assert by_row[8]["issues"][0]["field"] == "contact_phone"


def test_rows_filter_by_issue_code(client, created_batch: dict) -> None:
    body = client.get(
        f"/api/imports/{created_batch['id']}/rows", params={"issue_code": "DUPLICATE_IN_FILE", "page_size": 100}
    ).json()
    assert body["total"] == 2
    assert {item["row_number"] for item in body["items"]} == {1, 7}
    assert all("DUPLICATE_IN_FILE" in item["issue_codes"] for item in body["items"])


def test_rows_filter_by_severity(client, created_batch: dict) -> None:
    body = client.get(
        f"/api/imports/{created_batch['id']}/rows", params={"severity": "warning", "page_size": 100}
    ).json()
    assert body["total"] == 3
    assert {item["row_number"] for item in body["items"]} == {1, 7, 8}
    codes = {code for item in body["items"] for code in item["issue_codes"]}
    assert codes == {"DUPLICATE_IN_FILE", "INVALID_PHONE"}


def test_rows_contain_diff_between_file_and_target(client, created_batch: dict) -> None:
    body = client.get(
        f"/api/imports/{created_batch['id']}/rows", params={"action": "create", "page_size": 1}
    ).json()
    row = body["items"][0]
    assert row["raw_data"]["Enterprise code"] == "MB-1001"
    assert row["mapped_data"]["company_name"] == "Aurora Sample Works"
    assert row["mapped_data"]["annual_fee_cents"] == 128000
    assert row["diff"]["existing_id"] is None
    changed = {change["field"]: change for change in row["diff"]["changes"]}
    assert changed["annual_fee_cents"] == {"field": "annual_fee_cents", "before": None, "after": 128000}


def test_rows_with_invalid_issue_code_filter_value_is_empty(client, created_batch: dict) -> None:
    body = client.get(
        f"/api/imports/{created_batch['id']}/rows", params={"issue_code": "NO_SUCH_CODE"}
    ).json()
    assert body["total"] == 0
    assert body["items"] == []


def test_rows_with_invalid_action_value_returns_422(client, created_batch: dict) -> None:
    response = client.get(f"/api/imports/{created_batch['id']}/rows", params={"action": "explode"})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_rows_of_missing_batch_returns_404(client) -> None:
    import uuid

    response = client.get(f"/api/imports/{uuid.uuid4()}/rows")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
