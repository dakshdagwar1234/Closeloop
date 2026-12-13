# CloseLoop Evaluation Results

All results below are taken directly from recorded runs in `evals/`. **Sample sizes are small** (`15` dev intake cases, `10` holdout intake cases, `3` Step 3 resolution scenarios, and `2` Step 4 live PRD scenarios), so percentages should be interpreted as directional checks rather than statistically significant benchmarks.

---

## 1. Unit & Baseline Tests (Fake LLM / No Live API)

- `pytest sandbox/tests -v` — baseline tests for the unpatched `sandbox/` app.
- `pytest evals/hidden_tests -v` — `2` acceptance tests (`test_dashboard_excludes_reversed_payments`, `test_dashboard_groups_by_ist_business_day`) that fail on unpatched `sandbox/` and pass only when both bugs are fixed.
- `pytest backend/tests -v` — unit tests using fake LLMs covering Groq retry/fallback, intake agent turns, sandbox path traversal guards, read-only SQLite + tool auditing, resolver retry/escalation, RBAC/ownership, PRD versioning/diffs, stakeholder conflicts, idempotent approvals/tickets, and confirm/reopen.

---

## 2. Intake & Classification (`evals/intake/`)

Evaluated on `cases.json` (`n = 15`) and an untouched holdout set `holdout_cases.json` (`n = 10`, `2` per class). All recorded runs below were answered by `openai/gpt-oss-120b`.

| Eval Set | Accuracy | Repeated Questions | Avg Turns | Total Tokens | Avg Latency | Failed Cases (`expected -> predicted`) |
|---|---:|---:|---:|---:|---:|---|
| `results.json` (dev baseline, `n=15`) | `11/15` (`73.3%`) | `0` | `1.53` | `49,338` | `4,179 ms` | `eval-05` (`duplicate -> bug`), `eval-06` (`bug -> duplicate`), `eval-09` (`enhancement -> feature`), `eval-11` (`enhancement -> feature`) |
| `results_after.json` (dev after general fixes, `n=15`) | `12/15` (`80.0%`) | `0` | `1.33` | `43,297` | `3,111 ms` | `eval-02` (`bug -> config_or_operational`), `eval-11` (`enhancement -> feature`), `eval-13` (`config_or_operational -> bug`) |
| `holdout_baseline_results.json` (holdout baseline, `n=10`) | `6/10` (`60.0%`) | `0` | `1.40` | `28,331` | `3,610 ms` | `holdout-05` (`enhancement -> feature`), `holdout-06` (`enhancement -> feature`), `holdout-09` (`duplicate -> bug`), `holdout-10` (`duplicate -> feature`) |
| `holdout_after_results.json` (holdout after fixes, `n=10`) | `10/10` (`100.0%`) | `0` | `1.30` | `28,064` | `3,444 ms` | None |

---

## 3. Bug Investigation & Resolution (`evals/resolution/results.json`, `n=3`)

| Scenario | Final Status | Verdict / Category | Retries | Models Used | LLM Calls / Tokens | Outcome |
|---|---|---|---:|---|---|---|
| `step3-wrong-collections` | `resolved` | `confirmed_bug` / `bug` | `1` | `openai/gpt-oss-120b` | `11` / `34,670` | **Passed:** Opened [PR #1](https://github.com/dakshdagwar1234/Closeloop/pull/1) (`closeloop/fix-3-93ec16ea-369a`); verification tests `9 passed` (`3.86s`); both hidden tests in `evals/hidden_tests/test_collections_acceptance.py` **passed** (`2 passed` in `4.49s`). |
| `step3-calling-7pm` | `resolved` | `intentional_behavior` / `config_or_operational` | `0` | `openai/gpt-oss-120b` | `5` / `9,966` | **Passed:** Cited `sandbox/config.yaml` (`19:00`–`08:00`) and `sandbox/main.py` (`163–208`); no code patch or PR opened. |
| `step3-demo-failure-flag` | `needs_human` | `escalated` / `bug` | `2` | `openai/gpt-oss-120b`, `openai/gpt-oss-20b` | `11` / `33,422` | **Escalated (Partial):** Attempt 1 failed intentionally under `demo_wrong_first_patch=true` (`3 failed, 6 passed`); Attempts 2–3 fell back to `openai/gpt-oss-20b` and failed to match `old_text` verbatim in `sandbox/main.py`. Hidden tests not run. |

---

## 4. PRD Discovery & Conflict Live Eval (`evals/prd/results.json`, `n=2`)

| Scenario | Status | Models Used | LLM Calls / Tokens | Outcome |
|---|---|---|---|---|
| `ai_productivity` | `prd_draft` | `openai/gpt-oss-120b` | `5` / `6,706` (`8,109 ms`) | **Passed:** Produced `4` discovery questions, `3` existing-capability checks, `3` alternatives, and `prd_v1` with `3` requirements (`REQ-1`–`REQ-3`) and `TBD` placeholders for unknown `baseline`/`metrics`/`edge_cases`/`acceptance_criteria`. |
| `two_stakeholder_conflict` | `503` (`stopped_on_limit: true`) | `openai/gpt-oss-120b`, `openai/gpt-oss-20b` | — | **Incomplete (Automated Eval):** Stopped when both Groq models failed under rate/daily quota limits. Multi-stakeholder conflict handling is verified in mocked unit tests (`backend/tests/test_prd_and_ownership.py`). *Manual check:* The two-stakeholder conflict flow was later verified manually on the live deployment (conflict detected, both positions kept, resolved with a reason, producing PRD v3). |
