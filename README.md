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
app/models/tables.py           batches, mappings, rows, target records
tests/                         83 tests, all against a real PostgreSQL instance
scripts/live_smoke.py          boots uvicorn and exercises the routes over HTTP
scripts/export_openapi.py      writes docs/api/openapi.json without a database
```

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
- Uploaded files stay in `<storage_root>/<batch_id>/`; there is no retention policy yet.
- `GET /api/imports/{id}/report` streams the workbook in one response (no range requests).
