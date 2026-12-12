# Import task module (S2-IMP-009)

Historical member data import: upload a spreadsheet, confirm the column mapping, run a
dry-run, commit the valid rows, roll them back, poll progress and download a report.
The module ships as a standalone FastAPI application that the platform host mounts
under `/api`; every route lives below `/api/imports` and is tagged `imports` in the
OpenAPI document.

## Quick start

```bash
python -m venv .venv && . .venv/Scripts/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

export DATABASE_URL="postgresql+psycopg://<user>:<password>@<host>:<port>/<database>"
export IMPORT_BACKGROUND_MODE=threadpool            # inline for deterministic tests
python -m app                                       # PORT defaults to 8000
```

The schema is created idempotently on start (`ensure_schema`); no migration step is
required for a fresh database. `DATABASE_URL` is read from the environment only and is
never written to a file or a log entry.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/imports` | Upload a workbook (`multipart`: `file`, `source_type`, `site_id`); returns the parsed batch with its column mapping |
| GET | `/api/imports` | List batches, filter by `source_type`, `status`, `created_from`, `created_to`; `page_size` is capped at 100 |
| GET | `/api/imports/{id}` | Batch detail: status, counts, mapping revision, timestamps |
| PUT | `/api/imports/{id}/mapping` | Re-select the sheet and confirm `{target_field: column}` overrides; a `null` value unmaps a field |
| POST | `/api/imports/{id}/dry-run` | Re-validate every row in the background; `202` |
| GET | `/api/imports/{id}/rows` | Row preview with action, severity, issues and the diff against the target record; filters `action`, `severity`, `issue_code` |
| POST | `/api/imports/{id}/commit` | Queue the write of the valid rows; `202`, `409` while error rows remain and `skip_error_rows` is false |
| GET | `/api/imports/{id}/progress` | Processed/total, percent, ETA together with the current status |
| POST | `/api/imports/{id}/rollback` | Reverse a committed batch; `reason` is mandatory, `202` |
| POST | `/api/imports/{id}/cancel` | Allowed only from `parsed`, `dry_run_ready`, `dry_run_failed`; `409 INVALID_STATE` otherwise |
| GET | `/api/imports/{id}/report` | `format=json` (default) or `format=xlsx` download with a `Content-Disposition` file name |

Every failure uses the same envelope:

```json
{"code": "INVALID_STATE", "message": "Cannot cancel a batch in status 'committed'.", "detail": {"current_status": "committed", "allowed_statuses": ["dry_run_failed", "dry_run_ready", "parsed"]}}
```

## Rules that shape the result

- **Scoring.** Rows are normalised per field (money to integer cents, dates to ISO,
  phones stripped of formatting) and scored as `create`, `update`, `skip` or `error`.
  A repeated business key inside one file is a `warning`: the first occurrence creates
  the record and the later rows are skipped, so one file can never write a record twice.
- **Dry-run gate.** The dry-run fails when more than 25% of the rows are errors, when a
  required field has no column, or when the sheet is empty; the blockers are stored in
  `error_detail` and shown by the progress endpoint.
- **State machine.** `parsed -> dry_run_ready | dry_run_failed -> committing -> committed
  -> rolled_back`, plus `cancelled` from the three pre-commit states. Transitions take
  `SELECT ... FOR UPDATE` on the batch row, so two concurrent commands cannot overwrite
  each other; the background job is released only after that transaction commits.
- **Append-only audit.** A mapping revision soft-deletes the previous rows just before
  the re-scored rows are inserted, and the uniqueness of `(batch, sheet, row_number)`
  only applies to live rows, so history stays queryable.
- **Report safety.** Excel cells that start with `=`, `+`, `-` or `@` are neutralised
  before the workbook is written, so a spread sheet cannot smuggle a formula.

## Layout

```
app/api/routes/imports.py     HTTP surface, one handler per endpoint
app/services/import_service.py lifecycle, background jobs, mapping revisions
app/services/parse_service.py  workbook parsing, header matching, overrides
app/services/reconcile.py      normalisation, validation, duplicate detection, diffing
app/services/report.py         JSON and XLSX report builders
app/services/existing_index.py seam to the member master data (local SQL provider)
app/deps/identity.py          seam to the IAM module (S2-IAM): roles and site scope
app/models/tables.py           batches, mappings, rows, target records
tests/                         83 tests, all against a real PostgreSQL instance
scripts/live_smoke.py          boots uvicorn and exercises the routes over HTTP
scripts/export_openapi.py      writes docs/api/openapi.json without a database
```

## Identity and permissions (S2-IAM) integration point
*与身份权限模块（S2-IAM）的对接点 — the stub lives in `app/deps/identity.py`.*

The current user, its organization and its site scope reach the handlers through
FastAPI dependency injection: every route declares `principal: PrincipalDep` and
never reads a token, a header or a global itself. `app/deps/identity.py` is the
only module that knows where that principal comes from, so wiring the real S2-IAM
provider is a change to this one file — no route, service, schema or OpenAPI
description changes. The shipped build is a stub: `get_current_principal` ignores
the bearer token and returns one synthetic principal that holds every `import:*`
role and two sites.

**What the production provider has to return.** `Principal` is a frozen
dataclass; the provider fills it from the S2-IAM session or token (introspection
endpoint or JWT verification), and nothing else is needed:

| Field | Type | Comes from | Consumed by |
| --- | --- | --- | --- |
| `user_id` | `uuid.UUID` | the authenticated subject | `created_by` on the batch and its mapping revisions |
| `org_id` | `uuid.UUID` | the tenant of the session | `ImportBatch.org_id == principal.org_id` on every read and write; stored on each new batch |
| `site_ids` | `tuple[uuid.UUID, ...]` | the data scope granted to the caller | `ImportBatch.site_id.in_(principal.site_ids)` on every read; `assert_site()` on upload |
| `roles` | `tuple[str, ...]` | platform roles mapped to module permissions | `assert_role()` at the top of every handler |

**How `assert_role` / `assert_site` map to real roles and data scope.** A route
declares one of three permission codes: `import:read` (list, detail, rows,
progress, report), `import:write` (upload, mapping, dry-run, commit, cancel) or
`import:admin` (rollback). `assert_role(code)` passes when the code is in
`roles`, or when the caller holds `import:admin`; otherwise it answers
`403 FORBIDDEN` with `detail.required_role`. The platform-to-code mapping stays
in S2-IAM — an organization administrator maps to `import:admin`, a site
operator or data steward to `import:write`, an auditor to `import:read` — and
the module only compares the resulting codes. `assert_site(site_id)` passes when
the site is inside `site_ids`; upload is the only handler that receives a site
id from the client, everywhere else the scope is a query filter, so a batch of
another site or organization answers `404` instead of disclosing that it exists.

**Failure behaviour.** No token, an expired token or an unknown session is
answered before the handler runs with `401 UNAUTHENTICATED` and
`detail = {"scheme": "Bearer"}` (`AuthenticationRequiredError` in
`app/core/errors.py`); an authenticated caller without the required role, or
outside the site scope, gets `403 FORBIDDEN` with `detail.required_role` or
`detail.site_id`. Both use the shared `{code, message, detail}` envelope, and
every operation lists 401 and 403 in its OpenAPI responses. While the stub is in
place, `IAM_TRUST_HEADER=1` makes the dependency refuse the request with
`501 IAM_PROVIDER_PENDING` instead of trusting impersonation headers.

**The replacement in full.** Stub and production provider share one signature
and one return type, so the swap is the body of one function:

```python
def get_current_principal(authorization: str | None = Header(default=None)) -> Principal:
    claims = iam.introspect(bearer_token(authorization))  # S2-IAM session/token endpoint
    if claims is None:                                   # missing, expired or revoked
        raise AuthenticationRequiredError("Missing or invalid credentials.")
    return Principal(
        user_id=claims.user_id, org_id=claims.org_id,
        site_ids=tuple(claims.site_ids), roles=tuple(claims.roles),
    )
```

`Principal.assert_role` and `Principal.assert_site` already raise the right
envelope, and the repositories already filter by `org_id` and `site_ids`, so
nothing else moves. A test can also install a different principal through
`app.dependency_overrides[get_current_principal]` without touching production
code. This is the third seam next to the two listed under Layout and Known
limits — `DatabaseExistingIndexProvider` for member master data and the
thread-pool runner for background jobs — and, like them, it is one file.

## Tests

The suite runs against PostgreSQL 16 with a throw-away schema per session, so it needs
a reachable database and nothing else:

```bash
export TEST_DATABASE_URL="postgresql+psycopg://<user>:<password>@<host>:<port>/<database>"
python -m pytest -q                                  # 83 passed
python scripts/live_smoke.py 8123                    # boots the service and probes it
```

`docs/checks/` holds the recorded output: the OpenAPI export, the full pytest run, the
live smoke run and the acceptance-criteria selection.

## Known limits

- The background runner is an in-process thread pool. A multi-replica deployment needs a
  real queue; the service already writes its progress through `ProgressTracker`, so the
  swap is one class.
- `DatabaseExistingIndexProvider` stores the current member state in
  `import_target_records`. The production member master data service replaces this one
  class; nothing else in the module knows where the target records live.
- `app/deps/identity.py` answers with one synthetic principal; the production S2-IAM
  provider replaces that one file (see the section above).
- Uploaded files stay in `<storage_root>/<batch_id>/`; there is no retention policy yet.
- `GET /api/imports/{id}/report` streams the workbook in one response (no range requests).
