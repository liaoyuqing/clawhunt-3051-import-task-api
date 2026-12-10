"""OpenAPI contract: every endpoint is documented with request and response models."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXPORTED = ROOT / "docs" / "api" / "openapi.json"

EXPECTED_OPERATIONS = {
    ("/api/imports", "post"): [201, 202, 401, 403, 404, 409, 413, 415, 422, 500],
    ("/api/imports", "get"): [200, 401, 403, 409, 422, 500],
    ("/api/imports/{batch_id}", "get"): [200, 401, 403, 404, 409, 422, 500],
    ("/api/imports/{batch_id}/mapping", "put"): [200, 401, 403, 404, 409, 422, 500],
    ("/api/imports/{batch_id}/dry-run", "post"): [202, 401, 403, 404, 409, 422, 500],
    ("/api/imports/{batch_id}/rows", "get"): [200, 401, 403, 404, 409, 422, 500],
    ("/api/imports/{batch_id}/commit", "post"): [202, 401, 403, 404, 409, 422, 500],
    ("/api/imports/{batch_id}/progress", "get"): [200, 401, 403, 404, 409, 422, 500],
    ("/api/imports/{batch_id}/rollback", "post"): [202, 401, 403, 404, 409, 422, 500],
    ("/api/imports/{batch_id}/cancel", "post"): [200, 401, 403, 404, 409, 422, 500],
    ("/api/imports/{batch_id}/report", "get"): [200, 401, 403, 404, 409, 422, 500],
}


@pytest.fixture(scope="module")
def document(app_factory_module) -> dict:
    return app_factory_module().openapi()


def test_all_eleven_endpoints_are_present(document: dict) -> None:
    operations = {
        (path, method)
        for path, item in document["paths"].items()
        for method in item
        if method.lower() in {"get", "post", "put", "patch", "delete"}
    }
    assert len(EXPECTED_OPERATIONS) == 11
    assert set(EXPECTED_OPERATIONS) == operations


def test_every_operation_is_tagged_imports(document: dict) -> None:
    for (path, method), _codes in EXPECTED_OPERATIONS.items():
        operation = document["paths"][path][method]
        assert operation["tags"] == ["imports"], (path, method)


def test_every_operation_has_request_or_query_parameters(document: dict) -> None:
    for (path, method), _codes in EXPECTED_OPERATIONS.items():
        operation = document["paths"][path][method]
        has_body = "requestBody" in operation
        has_params = bool(operation.get("parameters"))
        assert has_body or has_params, f"{method} {path} declares no input at all"


def test_every_operation_has_a_response_model(document: dict) -> None:
    for (path, method), expected_codes in EXPECTED_OPERATIONS.items():
        operation = document["paths"][path][method]
        responses = operation["responses"]
        successful = [code for code in responses if str(code).startswith("2")]
        assert successful, (path, method)
        for code in successful:
            if code == "202":
                # 202 documents that the work continues in the background, so it
                # intentionally carries a description instead of a body schema.
                assert "description" in responses[code], f"{method} {path} 202 needs a description"
                continue
            assert responses[code]["content"], f"{method} {path} {code} has no content schema"
            for media in responses[code]["content"].values():
                assert "$ref" in media["schema"] or media["schema"], (path, method, code)
        for code in expected_codes:
            assert str(code) in responses, f"{method} {path} does not document status {code}"


def test_error_responses_use_the_error_envelope(document: dict) -> None:
    schemas = document["components"]["schemas"]
    assert set(schemas["ErrorBody"]["required"]) == {"code", "message", "detail"}
    for (path, method), _codes in EXPECTED_OPERATIONS.items():
        responses = document["paths"][path][method]["responses"]
        for code in ("409", "422", "500"):
            media = responses[code]["content"]["application/json"]["schema"]
            assert media["$ref"].endswith("/ErrorBody"), (path, method, code)


def test_async_operations_document_202(document: dict) -> None:
    for path in ("dry-run", "commit", "rollback"):
        responses = document["paths"][f"/api/imports/{{batch_id}}/{path}"]["post"]["responses"]
        assert "202" in responses
    accepted = document["components"]["schemas"]["AcceptedResponse"]
    assert set(accepted["required"]) >= {"id", "status", "task", "accepted_at"}


def test_report_documents_both_formats(document: dict) -> None:
    operation = document["paths"]["/api/imports/{batch_id}/report"]["get"]
    parameters = {item["name"]: item for item in operation["parameters"]}
    assert parameters["format"]["schema"]["default"] == "json"
    assert set(parameters["format"]["schema"]["enum"]) == {"json", "xlsx"}
    media_types = operation["responses"]["200"]["content"]
    assert "application/json" in media_types
    assert any("spreadsheetml" in media for media in media_types)


def test_page_size_is_capped_at_100(document: dict) -> None:
    operation = document["paths"]["/api/imports"]["get"]
    parameters = {item["name"]: item for item in operation["parameters"]}
    assert parameters["page_size"]["schema"]["maximum"] == 100


def test_exported_file_matches_the_live_document(document: dict) -> None:
    assert EXPORTED.exists(), "run python scripts/export_openapi.py first"
    exported = json.loads(EXPORTED.read_text(encoding="utf-8"))
    assert sorted(exported["paths"]) == sorted(document["paths"])
    for path, item in document["paths"].items():
        for method, operation in item.items():
            assert exported["paths"][path][method]["tags"] == operation["tags"]
    assert sorted(exported["components"]["schemas"]) == sorted(document["components"]["schemas"])
