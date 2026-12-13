# CloseLoop Architecture

## System Overview

CloseLoop separates the user-facing control plane (`frontend/` + `backend/`) from the target business application (`sandbox/`). All LLM outputs are schema-validated with Pydantic, persisted in Neon Postgres, and audited in `audit_log`.

```mermaid
flowchart TD
    UI["Frontend SPA (React + Vite on Vercel)"] -->|Bearer JWT + REST| API["FastAPI Backend (Render)"]
    API --> AUTH["Auth & RBAC Guard (HS256 JWT + Owner Checks)"]
    AUTH --> GRAPH["Intake & Classification (LangGraph + PostgresSaver)"]
    GRAPH --> TOOLS_RO["Read-Only Intake Tools (search_docs, find_similar_cases)"]
    GRAPH -->|duplicate check| DUP{"Duplicate?"}
    DUP -->|yes| DONE_DUP["Classified: duplicate"]
    DUP -->|no| CLS{"Category?"}

    CLS -->|bug or config_or_operational| RES["Resolution Service (backend/resolver.py)"]
    RES --> SANDBOX_TOOLS["AuditedSandboxToolbox (read_code, search_logs, query_database ?mode=ro)"]
    RES --> TEMP["Isolated Temp Copy (pytest + stripped env + 25s timeout)"]
    TEMP -->|tests pass + bug| GH["GitHub Git Data API (closeloop/fix-* PR -> main)"]
    TEMP -->|2 retries exhausted| ESC["Escalate: needs_human"]
    RES -->|intentional policy| NOCODE["Resolved: no code change"]

    CLS -->|feature or enhancement| PRD["PRD Service (backend/prd.py)"]
    PRD --> VER["Versioned PRD + Deterministic Diff"]
    PRD --> CONF["Non-Overwriting Conflicts (409 blocks approval)"]
    CONF -->|stakeholder resolves & approves| TKT["Idempotent Requirement-Linked Tickets"]
    TKT --> FUP["Follow-Up Scanner & Requester Confirm/Reopen"]

    API --> DB[("Neon Postgres")]
    SANDBOX_TOOLS --> SBX[("sandbox/ SQLite & Docs")]
```

---

## Core Workflows

### 1. Authentication, RBAC & Rate Limiting (`backend/auth.py`, `backend/ratelimit.py`)
- Seeded demo users are stored in Postgres (`users` table) with bcrypt password hashes.
- `LoginRequest` rejects extra fields (`extra="forbid"`), preventing client-supplied role selection.
- Case endpoints enforce ownership for `requester` (`owner_id == user.id`), restrict PRD approval strictly to `stakeholder`, restrict conflict resolution and stakeholder feedback to `stakeholder`/`admin`, and restrict ticket updates and `/follow-ups/run` to `engineer`/`admin`.
- LLM-backed routes (`POST /cases`, `POST /cases/{id}/messages`, `POST /cases/{id}/prd`, `POST /cases/{id}/prd/feedback`, `POST /cases/{id}/prd/conflicts/{conflict_id}/resolve`) are protected by a per-user `SlidingWindowRateLimiter`.

### 2. Intake & Classification (`backend/graph.py`, `backend/llm.py`)
- Implemented as a LangGraph state graph checkpointed in Postgres via `PostgresSaver`.
- **Groq Client:** Uses `GROQ_MODEL` (`openai/gpt-oss-120b`) at `temperature=0` with Pydantic validation and one repair retry. On daily rate limits (`TPD`/`RPD` `429`), it short-circuits immediately to `GROQ_FALLBACK_MODEL` (`openai/gpt-oss-20b`) without sleeping; if both fail or exhaust quota, it records an error or marks the case `needs_human`.
- **Intake Rules:** Extracts `known_facts` and `unknown_items`, asks at most 2 contextual questions per turn (hard limit 5 turns), avoids re-asking known or `"I don't know"` items, and challenges vague statements.
- **Duplicate Check & Reclassification:** Runs a dedicated duplicate comparison step (symptom + likely cause) using Postgres full-text search (`find_similar_cases`), checks `sandbox/` docs (`search_docs`, path-restricted to `sandbox/`), and appends every classification revision to `classifications` history.

### 3. Bug Investigation & Safe Resolution (`backend/resolver.py`, `backend/tools.py`, `backend/github_client.py`)
- Triggered for `bug` cases and behavior/data complaints initially classified as `config_or_operational`.
- `AuditedSandboxToolbox` enforces canonical path containment inside `sandbox/`, opens SQLite read-only (`?mode=ro`) for single-statement `SELECT`/`WITH` queries only, and logs every call to `audit_log`.
- **Resolution Loop:** Establish expected vs actual behavior from `sandbox/` docs -> write a failing reproduction test -> propose root cause + patch -> run repro + existing tests in a `TemporaryDirectory` copy with `stripped_test_env` (no secrets) and a `25s` timeout.
- Retries up to 2 times on test failure; escalates with a full report if unresolved. Only when all tests pass does `GitHubClient` push a `closeloop/fix-*` branch and open a PR targeting `main` (never pushing to `main` or merging).

### 4. Versioned PRDs, Conflicts, Tickets & Follow-Ups (`backend/prd.py`, `backend/followup.py`)
- Drafts structured PRDs (`problem`, `users`, `current_process`, `baseline`, `scope`, `out_of_scope`, `requirements` with IDs/sources, `edge_cases`, `open_questions`, `acceptance_criteria`, `metrics`). Unknown fields stay `"TBD"`, and LLM-proposed `acceptance_criteria`, `edge_cases`, and `metrics` are prefixed `"Proposed - needs stakeholder confirmation"`.
- New inputs create immutable `prd_versions` rows with deterministic `diff_from_previous` and Python-enforced preservation of `agreed` requirements.
- Contradicting stakeholder statements are stored side-by-side in `prd_conflicts` (`position_a`, `position_b`, `proposed_options`) and block approval (`409 Conflict`) until resolved by an authorized stakeholder with an explicit decision and reason.
- Approving a specific PRD version idempotently generates engineering `tickets` linked to `requirement_ids`.
- `POST /follow-ups/run` deterministically emits `notifications` for missing info, open conflicts, pending approvals, blocked tickets, and progress updates. Requesters confirm or reopen (with required `reason`) via shared `/confirm` and `/reopen` endpoints.
