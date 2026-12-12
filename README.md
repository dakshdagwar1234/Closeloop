# CloseLoop

CloseLoop is an AI agent system that turns vague business complaints into verified resolutions (bug fix via PR, PRD, config change, or duplicate).

## Repository Structure

- `backend/` — Core CloseLoop FastAPI application (skeleton for Step 1).
- `frontend/` — Frontend workspace (empty in Step 1).
- `sandbox/` — Target "collections" FastAPI + SQLite application with deterministic seeding, structured logging, compliance docs, and baseline tests.
- `evals/` — Acceptance evaluation tests (`evals/hidden_tests/`).
- `docs/` — Architecture and decision logs (`docs/decision_log.md`).

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
```

## Sandbox Quickstart

Seed the SQLite database:

```bash
python -m sandbox.seed
```

Run the sandbox API:

```bash
uvicorn sandbox.main:app --reload --port 8001
```

Run the backend API stub:

```bash
uvicorn backend.main:app --reload --port 8000
```

## Running Tests

Baseline sandbox tests:

```bash
pytest sandbox/tests -v
```

Acceptance evaluation tests:

```bash
pytest evals/hidden_tests -v
```
