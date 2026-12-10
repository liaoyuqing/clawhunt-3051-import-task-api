"""Commit, progress and rollback: the asynchronous lifecycle."""

import uuid

from tests.conftest import upload


def _ready(client, batch_id: str) -> dict:
    started = client.post(f"/api/imports/{batch_id}/dry-run")
    assert started.status_code == 202, started.text
    detail = client.get(f"/api/imports/{batch_id}").json()
    assert detail["status"] == "dry_run_ready", detail
    return detail


def test_dry_run_is_accepted_with_202_and_finishes_ready(client, created_batch: dict) -> None:
    response = client.post(f"/api/imports/{created_batch['id']}/dry-run")
    assert response.status_code == 202
    body = response.json()
    assert body["id"] == created_batch["id"]
    assert body["task"] == "dry_run"
    assert body["status"] in {"dry_run_ready", "parsed"}
    detail = client.get(f"/api/imports/{created_batch['id']}").json()
    assert detail["status"] == "dry_run_ready"
    assert detail["counts"]["create"] == 5
    assert detail["counts"]["skip"] == 1  # the repeated business key is skipped
    assert detail["counts"]["error"] == 2


def test_progress_reports_processed_total_and_percent(client, created_batch: dict) -> None:
    _ready(client, created_batch["id"])
    body = client.get(f"/api/imports/{created_batch['id']}/progress").json()
    assert set(body) >= {"processed", "total", "percent", "status"}
    assert body["status"] == "dry_run_ready"
    assert body["total"] == 8
    assert body["processed"] == 8
    assert body["percent"] == 100
    assert body["counts"]["total_rows"] == 8


def test_dry_run_fails_when_errors_exceed_the_limit(client, site_id: str) -> None:
    from tests.conftest import COMPANY_HEADERS, build_csv

    rows = [COMPANY_HEADERS, ["", "Missing key", "Industry", "Region", "", "", "", "", "", "", 1]]
    batch = upload(client, build_csv(rows), site_id=site_id, name="bad.csv")
    assert client.post(f"/api/imports/{batch['id']}/dry-run").status_code == 202
    detail = client.get(f"/api/imports/{batch['id']}").json()
    assert detail["status"] == "dry_run_failed"
    body = client.get(f"/api/imports/{batch['id']}/progress").json()
    assert body["status"] == "dry_run_failed"


def test_commit_requires_dry_run_first(client, created_batch: dict) -> None:
    response = client.post(f"/api/imports/{created_batch['id']}/commit", json={"skip_error_rows": True})
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "INVALID_STATE"
    assert body["detail"]["current_status"] == "parsed"


def test_commit_with_errors_without_skip_is_rejected(client, created_batch: dict) -> None:
    _ready(client, created_batch["id"])
    response = client.post(f"/api/imports/{created_batch['id']}/commit", json={"skip_error_rows": False})
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "INVALID_STATE"
    assert body["detail"]["error_rows"] == 2


def test_commit_writes_rows_and_returns_202(client, created_batch: dict) -> None:
    _ready(client, created_batch["id"])
    response = client.post(f"/api/imports/{created_batch['id']}/commit", json={"skip_error_rows": True})
    assert response.status_code == 202
    assert response.json()["status"] in {"committing", "committed"}
    detail = client.get(f"/api/imports/{created_batch['id']}").json()
    assert detail["status"] == "committed"
    assert detail["counts"]["committed"] == 5
    assert detail["committed_at"] is not None
    rows = client.get(
        f"/api/imports/{created_batch['id']}/rows", params={"action": "create", "page_size": 100}
    ).json()["items"]
    assert all(item["committed"] is True for item in rows)


def test_commit_closes_the_batch_against_cancel(client, created_batch: dict) -> None:
    """Acceptance criterion 2: cancel on a committed batch returns 409 INVALID_STATE."""
    _ready(client, created_batch["id"])
    assert client.post(f"/api/imports/{created_batch['id']}/commit", json={"skip_error_rows": True}).status_code == 202
    assert client.get(f"/api/imports/{created_batch['id']}").json()["status"] == "committed"

    response = client.post(f"/api/imports/{created_batch['id']}/cancel")
    assert response.status_code == 409
    body = response.json()
    assert set(body) == {"code", "message", "detail"}
    assert body["code"] == "INVALID_STATE"
    assert body["detail"]["current_status"] == "committed"
    assert body["detail"]["allowed_statuses"] == ["dry_run_failed", "dry_run_ready", "parsed"]
    assert client.get(f"/api/imports/{created_batch['id']}").json()["status"] == "committed"


def test_second_commit_is_rejected(client, created_batch: dict) -> None:
    _ready(client, created_batch["id"])
    client.post(f"/api/imports/{created_batch['id']}/commit", json={"skip_error_rows": True})
    again = client.post(f"/api/imports/{created_batch['id']}/commit", json={"skip_error_rows": True})
    assert again.status_code == 409
    assert again.json()["code"] == "INVALID_STATE"


def test_commit_on_dry_run_failed_requires_skip(client, site_id: str) -> None:
    from tests.conftest import COMPANY_HEADERS, build_csv

    rows = [COMPANY_HEADERS, ["", "Missing key", "", "", "", "", "", "", "", "", 1]]
    batch = upload(client, build_csv(rows), site_id=site_id, name="bad2.csv")
    client.post(f"/api/imports/{batch['id']}/dry-run")
    assert client.get(f"/api/imports/{batch['id']}").json()["status"] == "dry_run_failed"
    blocked = client.post(f"/api/imports/{batch['id']}/commit", json={"skip_error_rows": False})
    assert blocked.status_code == 409
    accepted = client.post(f"/api/imports/{batch['id']}/commit", json={"skip_error_rows": True})
    assert accepted.status_code == 202
    assert client.get(f"/api/imports/{batch['id']}").json()["status"] == "committed"


def test_rollback_requires_reason(client, created_batch: dict) -> None:
    _ready(client, created_batch["id"])
    client.post(f"/api/imports/{created_batch['id']}/commit", json={"skip_error_rows": True})
    missing = client.post(f"/api/imports/{created_batch['id']}/rollback", json={})
    assert missing.status_code == 422
    assert missing.json()["code"] == "VALIDATION_ERROR"
    blank = client.post(f"/api/imports/{created_batch['id']}/rollback", json={"reason": "   "})
    assert blank.status_code == 422
    short = client.post(f"/api/imports/{created_batch['id']}/rollback", json={"reason": "x"})
    assert short.status_code == 422


def test_rollback_requires_a_committed_batch(client, created_batch: dict) -> None:
    response = client.post(
        f"/api/imports/{created_batch['id']}/rollback", json={"reason": "Wrong file uploaded"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE"


def test_rollback_returns_202_and_reverts_rows(client, created_batch: dict) -> None:
    _ready(client, created_batch["id"])
    client.post(f"/api/imports/{created_batch['id']}/commit", json={"skip_error_rows": True})
    response = client.post(
        f"/api/imports/{created_batch['id']}/rollback", json={"reason": "Duplicate upload of the 2026 roster"}
    )
    assert response.status_code == 202, response.text
    detail = client.get(f"/api/imports/{created_batch['id']}").json()
    assert detail["status"] == "rolled_back"
    assert detail["counts"]["rolled_back"] == 5
    assert detail["rollback_reason"] == "Duplicate upload of the 2026 roster"
    rows = client.get(f"/api/imports/{created_batch['id']}/rows", params={"page_size": 100}).json()["items"]
    assert all(item["committed"] is False for item in rows)
    second = client.post(f"/api/imports/{created_batch['id']}/rollback", json={"reason": "again"})
    assert second.status_code == 409
    assert second.json()["code"] == "INVALID_STATE"


def test_cancel_is_allowed_from_parsed(client, created_batch: dict) -> None:
    response = client.post(f"/api/imports/{created_batch['id']}/cancel", json={"reason": "Wrong quarter"})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "cancelled"
    progress = client.get(f"/api/imports/{created_batch['id']}/progress").json()
    assert progress["status"] == "cancelled"
    again = client.post(f"/api/imports/{created_batch['id']}/cancel")
    assert again.status_code == 409
    assert again.json()["code"] == "INVALID_STATE"


def test_cancel_is_allowed_from_dry_run_ready(client, created_batch: dict) -> None:
    _ready(client, created_batch["id"])
    response = client.post(f"/api/imports/{created_batch['id']}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


def test_cancel_is_allowed_from_dry_run_failed(client, site_id: str) -> None:
    from tests.conftest import COMPANY_HEADERS, build_csv

    rows = [COMPANY_HEADERS, ["", "Missing key", "", "", "", "", "", "", "", "", 1]]
    batch = upload(client, build_csv(rows), site_id=site_id, name="bad3.csv")
    client.post(f"/api/imports/{batch['id']}/dry-run")
    assert client.get(f"/api/imports/{batch['id']}").json()["status"] == "dry_run_failed"
    response = client.post(f"/api/imports/{batch['id']}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


def test_cancel_on_missing_batch_returns_404(client) -> None:
    response = client.post(f"/api/imports/{uuid.uuid4()}/cancel")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_progress_of_missing_batch_returns_404(client) -> None:
    response = client.get(f"/api/imports/{uuid.uuid4()}/progress")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
