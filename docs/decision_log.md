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


---

## Step 2: Intake & Classification Agent

### 8. Direct `httpx` Groq Client vs. `groq` / `langchain-groq` SDK
- **Choice:** Implement `GroqClient` in `backend/llm.py` using `httpx` directly against Groq's OpenAI-compatible REST API (`/models` and `/chat/completions`).
- **Alternatives Rejected:** Installing and wrapping `groq` or `langchain-groq`.
- **Why:** Direct `httpx` calls give exact control over `temperature=0`, `GET /models` catalog verification, `Retry-After` and `x-ratelimit-reset-tokens` header parsing on `429`, per-model 60-second TPM throttling, single-retry Pydantic schema repair, strict primary-then-fallback ordering, and per-attempt token/latency telemetry—while remaining trivial to test deterministically with `httpx.MockTransport`.

### 9. LangGraph State & Neon Postgres Checkpointer (`PostgresSaver`)
- **Choice:** Use `langgraph.checkpoint.postgres.PostgresSaver` backed by `psycopg_pool.ConnectionPool` (`autocommit=True, prepare_threshold=0, row_factory=dict_row`) alongside five explicit relational tables (`cases`, `messages`, `case_facts`, `classifications`, `audit_log`).
- **Alternatives Rejected:** Storing only LangGraph binary checkpoints without relational tables, or using `MemorySaver`.
- **Why:** `PostgresSaver` persists graph turn state (`prior_questions`, intermediate investigation state) reliably across HTTP requests, while explicit relational tables allow indexed Postgres full-text search (`GIN` index on `to_tsvector`), immutable `classifications` history (`is_current` flag), `known` vs `unknown` fact tracking, and structured per-call audit telemetry.

### 10. Two-Call Per-Turn Graph (`intake_extract` -> `investigate` -> `classify_and_respond`)
- **Choice:** Structure each intake turn as two compact LLM calls (`IntakeExtractionOutput` and `ClassificationDecisionOutput`) separated by a deterministic tool-execution node (`search_docs` and `find_similar_cases`).
- **Alternatives Rejected:** A free-form ReAct tool-calling loop with unbounded tool steps, or a single combined extraction+classification call.
- **Why:** Running `investigate` deterministically between extraction and classification guarantees that sandbox docs/config (such as the 19:00–08:00 IST calling policy) and Postgres FTS similar cases are always checked before classifying, while capping LLM calls at 2 per turn keeps token usage compact for Groq's ~8K TPM free tier.

### 11. Strict Sandbox Containment in Read-Only Tools
- **Choice:** Enforce `Path.resolve()` + `is_relative_to(SANDBOX_ROOT)` in `backend/tools.py` (`resolve_sandbox_path`, `read_sandbox_file`, `search_docs`), rejecting absolute paths, drive letters, null bytes, `..` traversal, and symlinks resolving outside `sandbox/`.
- **Alternatives Rejected:** String prefix checks (`startswith("sandbox/")`) or exposing a generic workspace file reader.
- **Why:** String-only checks are easily bypassed by `docs/../../evals/...` or symlinks; canonical resolution guarantees `evals/` and `docs/` remain unreachable.

### 12. Dual `.env` Search Path & Resumable Eval Runner
- **Choice:** Load settings from both `.env` and `backend/.env` in `backend/config.py`, and persist incremental case results to `evals/intake/results.json` after every case in `evals/intake/run_eval.py`.
- **Alternatives Rejected:** Requiring `.env` only at repository root, or writing eval output only at the end of all 15 cases.
- **Why:** Supporting both `.env` locations avoids configuration mismatches, and incremental checkpointing lets the 15-case Groq eval resume after `429`/quota interruptions without re-spending tokens on completed cases.

### 13. Per-Case Eval Isolation & Reference Case Scoping
- **Choice:** Update `evals/intake/run_eval.py` (`cleanup_eval_data`) to delete only eval-prefixed rows (`evalrun-%`, `eval-ref-%`, `eval-holdout-ref-%`, and declared seed IDs) before each eval case and seed only that case's `reference_cases`.
- **Alternatives Rejected:** Truncating the `cases` table globally or keeping prior eval cases accumulated in Postgres across a run.
- **Why:** Accumulating earlier eval runs polluted Postgres FTS (`eval-06` matched `evalrun-eval-05`), whereas prefix-scoped cleanup isolates each case cleanly without ever touching non-eval user cases.

### 14. Two-Tier Postgres Full-Text Search & Dedicated `duplicate_check` Node
- **Choice:** Upgrade `search_similar_cases_fts` in `backend/db.py` to prefer `plainto_tsquery` (AND) matches first and supplement with `to_tsquery` (OR) keyword matches for recall, and insert a dedicated `duplicate_check` LangGraph node (`DuplicateCheckOutput`: `is_duplicate`, `matched_case_id`, `reason`) between `investigate` and `classify_and_respond`.
- **Alternatives Rejected:** Pure `plainto_tsquery` (too strict on synonymous complaints), pure `|` OR ranking (flooded top-K by repeated generic terms), or letting the classifier infer duplicates inline without a dedicated comparison step.
- **Why:** Separating symptom+cause duplicate comparison from final category assignment prevents a visible code defect in `sandbox/` from overriding an already-tracked case (`eval-05`, `holdout-09`, `holdout-10`), while rejecting topic-only overlap.

### 15. General Category Boundary Definitions in Classifier Prompt
- **Choice:** Define the five categories purely by general structural criteria in `backend/prompts.py` (`bug`, `enhancement`, `feature`, `config_or_operational`, `duplicate`) without referencing any specific eval wording.
- **Alternatives Rejected:** Adding case-specific keywords or examples to the prompt.
- **Why:** Clarifying `enhancement` ("improves or extends an existing capability, e.g. an existing endpoint, response, or screen") vs `feature` ("a capability that does not exist in any form") generalizes cleanly—raising frozen holdout accuracy from 60.0% (`6/10`) to 100.0% (`10/10`) and primary eval accuracy from 73.3% (`11/15`) to 80.0% (`12/15`).

---

## Step 3: Bug Investigation, Verification & GitHub PR Resolution

### 16. Isolated Temporary Sandbox Copies & Secret-Stripped Test Execution
- **Choice:** Copy `sandbox/` and `pyproject.toml` into `tempfile.TemporaryDirectory` inside `backend/resolver.py` before writing reproduction tests or applying candidate patches, executing `pytest` via `run_tests` with a strict timeout (`25s`) and `stripped_test_env` (omitting `GROQ_API_KEY`, `DATABASE_URL`, `GITHUB_TOKEN`, and all non-OS env vars).
- **Alternatives Rejected:** Patching files directly in the live working tree on `main` or passing full `os.environ` to test subprocesses.
- **Why:** Running in an isolated temporary directory preserves the unpatched local `sandbox/` baseline for future evals, prevents partial/failed patches from polluting the repository, and guarantees sandboxed tests cannot read credentials.

### 17. Read-Only SQLite (`?mode=ro`) & Audited Tool Facade (`AuditedSandboxToolbox`)
- **Choice:** Enforce `file:<path>?mode=ro` URI connections plus single-statement `SELECT`/`WITH` validation (`_validate_select_only_sql`) in `query_database`, `resolve_sandbox_path` containment in `read_code`/`search_logs`, and `AuditedSandboxToolbox` audit logging for every allowed and denied tool invocation.
- **Alternatives Rejected:** Opening SQLite with default read-write flags or relying on prompt instructions alone to prevent `evals/` or `docs/` access.
- **Why:** Code-enforced read-only connections and canonical path checks guarantee strict least-privilege boundaries even under malformed or adversarial model outputs.

### 18. GitHub Git Data API PR Creation (Never Pushing to `main` or Merging)
- **Choice:** Use `GitHubClient.create_branch_commit_and_pr` (GitHub REST blobs/trees/commits/refs/pulls) to push atomic commits strictly to `closeloop/fix-*` branches and open PRs targeting `main`, explicitly rejecting `main`/`master` refs and implementing no merge endpoint.
- **Alternatives Rejected:** Checking out branches in the local working directory or shelling out to `git push`.
- **Why:** Using the Git Data API keeps the local repository state untouched and avoids any accidental branch checkout or push to `main`.

### 19. Contiguous `read_code` Slices & Line-Number Prefix Normalization
- **Choice:** Increase `read_code` `max_chars` to `5500` with accurate truncated `end_line` reporting, read contiguous slices of `sandbox/main.py` during investigation, and strip accidental `N: ` line-number prefixes when matching `old_text` in `ResolutionService`.
- **Alternatives Rejected:** Returning truncated snippets with misleading `end_line` bounds or using fuzzy diffing.
- **Why:** Initial Step 3 eval runs showed `3500`-char truncation hid the SQL query in `sandbox/main.py` (`old_text not found verbatim`). Accurate `end_line` tracking and contiguous reads fixed `step3-wrong-collections` (`PR #1`, both hidden tests passing), while fallback `openai/gpt-oss-20b` under `429` daily limits still escalated on exact `old_text` matching in `step3-demo-failure-flag`—highlighting multi-line edit matching on smaller fallback models as a remaining limitation.

---

## Step 4: Product Requirements, Approvals, Ownership & Follow-Ups

### 20. HS256 JWT Auth + Bcrypt Seeded Demo Users (Zero Extra Dependencies)
- **Choice:** Implement `backend/auth.py` using `bcrypt==5.0.0` for password hashing and standard-library `hmac`/`hashlib`/`base64` for RFC 7519 HS256 JWT tokens, seeding 6 demo users (`requester1`, `requester2`, `stakeholder1`, `stakeholder2`, `engineer1`, `admin1`) idempotently into a Postgres `users` table.
- **Alternatives Rejected:** Installing additional JWT libraries (`pyjwt`/`python-jose`) or allowing a `role` field in login/register payloads.
- **Why:** Reusing `bcrypt` + stdlib HMAC avoids dependency conflicts while keeping auth self-contained, and `LoginRequest` (`extra="forbid"`) guarantees users cannot choose or escalate their own role.

### 21. Strict Endpoint RBAC & Requester Case Ownership
- **Choice:** Store `cases.owner_id` on `POST /cases`, restrict `requester` views/messages/PRD triggers/confirm/reopen to `owner_id == user.id`, restrict `POST /cases/{id}/prd/approve` strictly to `stakeholder`, restrict `POST /cases/{id}/prd/feedback` and conflict resolution to `stakeholder`/`admin`, and restrict `PATCH /tickets/{id}` and `POST /follow-ups/run` to `engineer`/`admin`.
- **Alternatives Rejected:** Treating all authenticated users as global case readers or allowing admins/engineers to self-approve PRDs.
- **Why:** Enforces strict separation of duties across requesters, stakeholders, and engineers on every endpoint without modifying Step 2 intake or Step 3 resolution behavior.

### 22. PRD Versioning with Deterministic Diff & Agreed-Requirement Preservation
- **Choice:** Store immutable snapshots in `prd_versions` (`version_number`, `content`, `diff_from_previous`), compute structured diffs deterministically in `compute_prd_diff`, and enforce `_preserve_agreed_requirements` in Python so `agreed` requirements and `TBD` placeholders cannot be overwritten or hallucinated away across versions.
- **Alternatives Rejected:** In-place PRD updates or relying solely on LLM prompts to compute diffs and retain prior requirements.
- **Why:** Deterministic diffing and agreement preservation guarantee auditability across iterations and prevent accidental loss of approved scope.

### 23. Non-Overwriting Stakeholder Conflicts & Idempotent Requirement-Linked Tickets
- **Choice:** Record contradicting stakeholder inputs in `prd_conflicts` (`position_a`, `position_b`, authors, `proposed_options`, `status='open'`), reject `POST /cases/{id}/prd/approve` with `409 Conflict` while any conflict is open, require an explicit `chosen_option`, `decision`, and `reason` to resolve, and generate tickets deterministically once per `(case_id, prd_version_id)` with every ticket linked to `requirement_ids`.
- **Alternatives Rejected:** Overwriting earlier stakeholder statements on conflict or spending extra LLM calls for ticket breakdown.
- **Why:** Preserving both sides prevents silent scope overrides, and deterministic ticket generation guarantees idempotency and 100% requirement traceability even under strict LLM rate limits.

### 24. Shared Confirm/Reopen & Deterministic Follow-Up Scanner
- **Choice:** Share `POST /cases/{id}/confirm` and `POST /cases/{id}/reopen` (requiring `reason`) across both PRD and bug cases, and implement `POST /follow-ups/run` as a deterministic scanner emitting `notifications` (`missing_info_reminder`, `pending_approval_reminder`, `blocker_alert`, `progress_update`) with full `audit_log` entries.
- **Alternatives Rejected:** Separate confirm/reopen flows for bugs vs PRDs or LLM-driven follow-up polling.
- **Why:** Unifying confirmation/reopening ensures consistent ownership auditing, and deterministic follow-up scanning incurs zero token cost.

---

## Step 5: Minimal React UI & Production Deployment Preparation

### 25. Marked PRD Proposals & Daily Quota Short-Circuit
- **Choice:** Update `backend/prd.py` (`PRD_DRAFT_SYSTEM_PROMPT` + `_mark_proposed_items`) so drafted `acceptance_criteria`, `edge_cases`, and `metrics` are explicitly prefixed with `"Proposed - needs stakeholder confirmation"` while unknown `problem`, `users`, `current_process`, and `baseline` remain `"TBD"`. Update `backend/llm.py` (`_is_daily_rate_limit` + `LLMQuotaExhaustedError`) to detect `TPD`/`RPD`/daily `429` limits and switch to `GROQ_FALLBACK_MODEL` immediately without sleeping, returning HTTP `429` (`Groq quota exhausted`) if both models hit quota.
- **Alternatives Rejected:** Sleeping `3x 65s` on daily quota errors or allowing unlabelled LLM metric guesses.
- **Why:** Prevents wasting minutes sleeping on exhausted daily quotas and makes unconfirmed PRD targets unmistakable to stakeholders.

### 26. Lightweight Vite + React UI & Security Hardening
- **Choice:** Build a minimal React + TypeScript + Vite SPA in `frontend/` (`LoginPage`, `CasesPage`, `CaseDetailPage`) with `frontend/vercel.json` SPA rewrites, and add `CORSMiddleware`, env-sourced demo passwords (`DEMO_*_PASSWORD`), production `JWT_SECRET` length enforcement, startup sandbox seeding, DB-checked `/health`, and per-user `SlidingWindowRateLimiter` on all 5 LLM endpoints, configured via `render.yaml`.
- **Alternatives Rejected:** Heavy UI component libraries, client-side password prefill, or unthrottled LLM routes.
- **Why:** Keeps the bundle small (`~193 kB` JS), avoids leaking credentials in frontend artifacts, and protects Groq free-tier limits on Render.


---

## Step 5b & Documentation: UI Polish & Project Documentation

### 27. UI Polish & Ownership-Aligned Controls (`frontend/` only)
- **Choice:** Refined the React UI with a light theme (`frontend/src/styles.css`), shared status/category badge helpers (`frontend/src/badges.ts`), structured PRD diff/evidence cards, a vertical audit timeline (removing raw `JSON.stringify` dumps), hidden empty sections, cold-start wake-up notices, and aligned Confirm/Reopen button visibility strictly with `user.role === "requester" && isOwner` (matching `backend/auth.py`).
- **Alternatives Rejected:** Leaving raw JSON audit/diff blocks or keeping `isOwner || isAdmin` on Confirm/Reopen (which produced `403` for `admin`).
- **Why:** Improves readability without touching backend routes or behavior, and prevents non-owner admins from seeing Confirm/Reopen controls that the backend rejects.

### 28. Consolidated Project Documentation (`README.md`, `docs/`)
- **Choice:** Replaced the Step 1 stub `README.md` with live deployment links (`https://closeloop-kappa.vercel.app`, `PR #1`), role summaries, setup instructions, and demo steps; added `docs/architecture.md` (Mermaid diagram + workflow), `docs/evaluation.md` (recorded numbers from `evals/` with explicit sample sizes), and `docs/known_limitations.md` (documenting the incomplete live conflict eval, `openai/gpt-oss-20b` edit failures, Groq free-tier quota, lack of live browser UI tests, and `query_database` `allowed: false` auditing on SQL errors).
- **Alternatives Rejected:** Leaving Step 1 stub docs or reporting unverified metrics/browser runs.
- **Why:** Ensures all documentation matches verified repository artifacts and recorded eval outputs without exposing secrets or passwords.
