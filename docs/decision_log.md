# CloseLoop Decision Log

## Step 1: Foundation & Sandbox Collections Service

### 1. Database Access: Standard-Library `sqlite3` vs. SQLAlchemy ORM
- **Choice:** Use Python's built-in `sqlite3` module with explicit SQL queries and `PRAGMA foreign_keys = ON`.
- **Alternatives Rejected:** SQLAlchemy ORM / SQLModel.
- **Why:** `sqlite3` is part of the Python standard library (zero extra runtime dependency; SQLAlchemy is not installed in the base environment), keeps database behavior transparent, and makes SQL-level date/status semantics straightforward to inspect and modify during evaluation runs.

### 2. Calling Window Configuration: `sandbox/config.yaml` vs. Hardcoded Constants or Env Vars
- **Choice:** Store the `19:00`–`08:00` IST calling restriction window and compliance reason in `sandbox/config.yaml`, loaded via `sandbox/config.py` with optional environment variable overrides (`SANDBOX_CONFIG_PATH`, `SANDBOX_DB_PATH`, `SANDBOX_LOG_PATH`).
- **Alternatives Rejected:** Hardcoding `19:00` / `08:00` in `sandbox/main.py`, or putting policy rules only in `.env`.
- **Why:** A dedicated YAML config makes policy changes explicit, human-readable, and easy for automated resolution workflows to inspect or update without touching application logic, while env overrides keep test isolation clean.

### 3. Blocked Call Response & Audit Behavior: HTTP `403` + Persisted `call_attempts` Row
- **Choice:** When `POST /calls` is invoked between `19:00` and `08:00` IST, persist a `call_attempts` record with `status = 'blocked'` and the configured `reason`, emit a structured JSON log entry (`event = 'call_blocked'`), and return HTTP `403 Forbidden` with the reason and IST timestamp.
- **Alternatives Rejected:** Returning `200 OK` with a warning flag, or rejecting with `403` without persisting to SQLite.
- **Why:** `403 Forbidden` accurately signals policy enforcement to API callers while persisting the attempt and writing a structured log guarantees a full compliance audit trail.

### 4. Deterministic Time Testing: FastAPI Dependency Injection (`get_current_utc`)
- **Choice:** Inject the current UTC `datetime` into `POST /calls` via a `get_current_utc` FastAPI dependency.
- **Alternatives Rejected:** Accepting a caller-supplied timestamp in the `POST /calls` request payload, or monkeypatching `datetime.datetime` globally.
- **Why:** Accepting a client-supplied timestamp in a compliance endpoint would allow callers to bypass the calling window, whereas dependency injection keeps production calls strictly tied to server UTC time while allowing tests to verify boundary hours cleanly via `app.dependency_overrides`.

### 5. Structured Logging: JSON-Lines File Logger
- **Choice:** Configure a `logging.FileHandler` with a custom `JsonLineFormatter` writing single-line JSON records to `sandbox/logs/collections.log`.
- **Alternatives Rejected:** Plain-text log lines or stdout-only logging.
- **Why:** JSON-lines files are both human-inspectable and trivially parseable by downstream diagnostic tooling and tests.

### 6. Seed Data Design & Acceptance Test Isolation
- **Choice:** Construct 13 deterministic payments across `2026-12-08` through `2026-12-12` spanning `success`, `reversed`, and `failed` statuses as well as UTC/IST midnight crossovers (`18:30Z`–`23:59Z`), and write two separate acceptance tests in `evals/hidden_tests/test_collections_acceptance.py` with hand-calculated expected totals.
- **Alternatives Rejected:** Testing both behaviors in a single assertion or on a single date where fixing one bug alone might appear ambiguous.
- **Why:** Having `2026-12-08` isolate status filtering (`reversed` vs `success` with midday UTC/IST) and `2026-12-09`/`2026-12-10`/`2026-12-11` cover IST boundary crossovers guarantees that both tests fail initially and fixing only one bug still leaves at least one acceptance test failing.

### 7. Preserving Empty `frontend/` Directory and Test Imports
- **Choice:** Add `frontend/.gitkeep` and `pyproject.toml` (`pythonpath = ["."]`).
- **Alternatives Rejected:** Leaving `frontend/` untracked by Git or requiring callers to set `PYTHONPATH=.` manually before running `pytest`.
- **Why:** Git does not track empty directories without a placeholder file, and `pyproject.toml` ensures `pytest sandbox/tests` and `pytest evals/hidden_tests` work out of the box from the repo root.
