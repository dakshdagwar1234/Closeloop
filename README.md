# CloseLoop

**CloseLoop** is an AI-assisted issue triage, investigation, and product specification system that turns vague business complaints into verified resolutions:

- **Bug Fix via Verified PR:** Investigates the target `sandbox/` codebase, reproduces the bug with a failing test, patches in an isolated temporary workspace, verifies all tests pass, and opens a GitHub Pull Request without touching `main`.
- **Config / Operational Verdict (No-Code):** Checks `sandbox/` docs and configuration before classifying policy-enforced behavior (such as calling-window restrictions) as intentional rather than a bug.
- **Duplicate Detection:** Runs a dedicated duplicate check against existing cases (symptom + likely cause) prior to classification.
- **Versioned PRD, Conflicts & Tickets:** For `feature` and `enhancement` requests, runs discovery, drafts versioned PRDs with structured diffs, records contradicting stakeholder positions without overwriting them, enforces stakeholder approval, creates requirement-linked engineering tickets idempotently, and tracks follow-ups through requester confirmation.

**Live UI:** https://closeloop-kappa.vercel.app  
**Demo video:** https://drive.google.com/file/d/14WlEatS4SoSk_St4VzcUBO0KY47ScSR5/view?usp=drive_link  
**Verified Bug-Fix PR (#1):** https://github.com/dakshdagwar1234/Closeloop/pull/1

> **Note:** When hosted on Render's free tier, the backend may take up to a minute to wake up on the first request.

---

## Roles & Seeded Demo Accounts

Authentication uses HS256 JWTs backed by bcrypt-hashed users in Postgres (`backend/auth.py`). Users cannot choose or escalate their own role at login. Demo account passwords are configured via environment variables (`DEMO_REQUESTER_PASSWORD`, `DEMO_STAKEHOLDER_PASSWORD`, `DEMO_ENGINEER_PASSWORD`, `DEMO_ADMIN_PASSWORD` in `.env.example`).

| Username | Role | Capabilities |
|---|---|---|
| `requester1`, `requester2` | `requester` | Submit cases, view/message only their own cases, trigger PRD drafting on own cases, confirm or reopen resolved cases. |
| `stakeholder1`, `stakeholder2` | `stakeholder` | View all cases, submit PRD feedback/requirements, resolve stakeholder conflicts, approve specific PRD versions. |
| `engineer1` | `engineer` | View all cases, update ticket status (`todo`, `in_progress`, `blocked`, `done`) and blocker reasons, run follow-up scans. |
| `admin1` | `admin` | Full visibility across cases, conflict resolution, ticket updates, and follow-up scans (cannot self-approve PRDs or bypass requester-only confirm/reopen). |

---

## Repository Structure

- `backend/` — FastAPI API, LangGraph intake workflow, Groq LLM client (`openai/gpt-oss-120b` + `openai/gpt-oss-20b` fallback), audited sandbox resolver, PRD/conflict/ticket/follow-up services, and Postgres persistence.
- `frontend/` — React + TypeScript + Vite web UI (`LoginPage`, `CasesPage`, `CaseDetailPage`).
- `sandbox/` — Target "collections" FastAPI + SQLite app with deterministic seeding, structured logs, compliance/metric docs, and baseline tests.
- `evals/` — Intake evaluation sets (`cases.json`, `holdout_cases.json`), hidden acceptance tests (`evals/hidden_tests/`), Step 3 resolution eval, and Step 4 PRD live eval.
- `docs/` — [architecture.md](docs/architecture.md), [evaluation.md](docs/evaluation.md), [known_limitations.md](docs/known_limitations.md), and [decision_log.md](docs/decision_log.md).

---

## Local Setup

### 1. Environment Configuration

```bash
cp .env.example .env
```

Set `GROQ_API_KEY`, `DATABASE_URL` (Neon Postgres), `GITHUB_TOKEN`, `JWT_SECRET` (32+ chars in production), and demo passwords in `.env` (or `backend/.env`). Never commit `.env` files.

### 2. Backend & Sandbox

```bash
pip install -r requirements.txt
python -m sandbox.seed
uvicorn backend.main:app --reload --port 8000
```

Health check: `GET http://localhost:8000/health`

### 3. Frontend

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Set `VITE_API_URL` when pointing at a remote backend.

### 4. Unit Tests (No Live LLM Calls)

```bash
pytest backend/tests sandbox/tests -v
```

---

## Demo Walkthrough

1. **Bug Investigation & PR (#1):** Sign in as `requester1` and submit a complaint about wrong collections dashboard totals. CloseLoop classifies it as `bug`, investigates `sandbox/main.py` + `sandbox/docs/dashboard_metrics.md`, reproduces the failure in a temp workspace, patches the IST day window and `status = 'success'` filter, passes all tests, and opens [PR #1](https://github.com/dakshdagwar1234/Closeloop/pull/1). Review evidence, PR link, and vertical audit timeline on the case page, then confirm or reopen as `requester1`.
2. **Policy / Operational Check (No Code Change):** Submit a complaint that agents cannot call customers after 7:00 PM. CloseLoop inspects `sandbox/docs/calling_compliance.md` and `sandbox/config.yaml`, confirms the 19:00–08:00 IST restriction is intentional, and resolves without a code patch.
3. **Feature PRD, Stakeholder Conflict & Tickets:** Submit a feature request as `requester1` and generate PRD v1. Sign in as `stakeholder1` and `stakeholder2` to add contradicting requirements — CloseLoop records both positions in `prd_conflicts` and blocks approval (`409 Conflict`). Resolve the conflict as `stakeholder1` with a chosen option and reason, approve the PRD to generate requirement-linked tickets, update ticket status as `engineer1`, run **Run Follow-Ups**, and confirm as `requester1`.
