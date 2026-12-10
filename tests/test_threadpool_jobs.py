"""Background execution with the production thread-pool runner.

Every other test file runs jobs inline so assertions are deterministic. This
module boots the application with ``IMPORT_BACKGROUND_MODE=threadpool`` and
polls ``/progress`` the way a front end would, proving that the 202 contract
holds when the work really happens after the response.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import httpx
import pytest

from app.core.config import Settings
from app.main import create_app
from tests.conftest import upload


@pytest.fixture()
def threaded_client(database, storage_root) -> Iterator[httpx.Client]:
    settings = Settings(background_mode="threadpool", parse_preview_rows=500)
    app = create_app(settings, database=database, storage_root=storage_root)
    from fastapi.testclient import TestClient

    http = TestClient(app, base_url="http://imports.test")
    try:
        yield http
    finally:
        http.close()
        app.state.services.runner.shutdown()


def _wait_for(client: httpx.Client, batch_id: str, statuses: set[str], timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = client.get(f"/api/imports/{batch_id}/progress").json()
        if last["status"] in statuses:
            return last
        time.sleep(0.02)
    raise AssertionError(f"batch {batch_id} stayed in {last.get('status')}")


def test_dry_run_returns_before_the_work_is_done(threaded_client, company_workbook: bytes, site_id: str) -> None:
    from app.deps.identity import STUB_SITE_ID

    batch = upload(threaded_client, company_workbook, site_id=site_id)
    response = threaded_client.post(f"/api/imports/{batch['id']}/dry-run")
    assert response.status_code == 202
    assert response.json()["task"] == "dry_run"
    final = _wait_for(threaded_client, batch["id"], {"dry_run_ready", "dry_run_failed"})
    assert final["status"] == "dry_run_ready"
    assert final["percent"] == 100
    assert final["processed"] == 8
    detail = threaded_client.get(f"/api/imports/{batch['id']}").json()
    assert detail["site_id"] == str(STUB_SITE_ID)


def test_threadpool_commit_reaches_committed(threaded_client, company_workbook: bytes, site_id: str) -> None:
    batch = upload(threaded_client, company_workbook, site_id=site_id)
    threaded_client.post(f"/api/imports/{batch['id']}/dry-run")
    _wait_for(threaded_client, batch["id"], {"dry_run_ready", "dry_run_failed"})
    accepted = threaded_client.post(f"/api/imports/{batch['id']}/commit", json={"skip_error_rows": True})
    assert accepted.status_code == 202
    final = _wait_for(threaded_client, batch["id"], {"committed", "failed"})
    assert final["status"] == "committed"
    detail = threaded_client.get(f"/api/imports/{batch['id']}").json()
    assert detail["counts"]["committed"] == 5


def test_threadpool_rollback_reaches_rolled_back(threaded_client, company_workbook: bytes, site_id: str) -> None:
    batch = upload(threaded_client, company_workbook, site_id=site_id)
    threaded_client.post(f"/api/imports/{batch['id']}/dry-run")
    _wait_for(threaded_client, batch["id"], {"dry_run_ready", "dry_run_failed"})
    threaded_client.post(f"/api/imports/{batch['id']}/commit", json={"skip_error_rows": True})
    _wait_for(threaded_client, batch["id"], {"committed"})
    accepted = threaded_client.post(
        f"/api/imports/{batch['id']}/rollback", json={"reason": "Threaded rollback check"}
    )
    assert accepted.status_code == 202
    final = _wait_for(threaded_client, batch["id"], {"rolled_back", "failed"})
    assert final["status"] == "rolled_back"


def test_threadpool_cancel_of_a_committed_batch_still_409(threaded_client, company_workbook: bytes, site_id: str) -> None:
    batch = upload(threaded_client, company_workbook, site_id=site_id)
    threaded_client.post(f"/api/imports/{batch['id']}/dry-run")
    _wait_for(threaded_client, batch["id"], {"dry_run_ready"})
    threaded_client.post(f"/api/imports/{batch['id']}/commit", json={"skip_error_rows": True})
    _wait_for(threaded_client, batch["id"], {"committed"})
    response = threaded_client.post(f"/api/imports/{batch['id']}/cancel")
    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE"
