"""Integration tests for LangGraph intake/classification workflow and FastAPI endpoints using a fake LLM."""

from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.auth import AuthUser, create_access_token, seed_demo_users
from backend.config import settings
from backend.db import PostgresStore
from backend.github_client import GitHubClient
from backend.graph import IntakeWorkflowService
from backend.llm import LLMCallAttempt, LLMCallFailedError, LLMResult
from backend.main import app, get_resolution_service, get_store, get_workflow_service
from backend.resolver import ResolutionService
from backend.schemas import (
    ClassificationDecisionOutput,
    DuplicateCheckOutput,
    IntakeExtractionOutput,
    InvestigationPlanOutput,
    InvestigationVerdictOutput,
)
from evals.intake.run_eval import cleanup_eval_data


class FakeLLM:
    """Deterministic fake LLM implementing StructuredLLM for unit/API tests."""

    def __init__(self, script_fn) -> None:
        self._script_fn = script_fn
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    def structured_call(
        self,
        *,
        messages: list[dict[str, str]],
        response_model: Any,
        max_completion_tokens: int = 1100,
    ) -> LLMResult:
        self.calls.append((response_model.__name__, messages))
        output = self._script_fn(response_model, messages, len(self.calls))
        if isinstance(output, Exception):
            raise output
        return LLMResult(
            data=output,
            model_used="fake-groq-model",
            prompt_tokens=120,
            completion_tokens=45,
            total_tokens=165,
            latency_ms=12.5,
            used_fallback=False,
            attempts=[
                LLMCallAttempt(
                    model_used="fake-groq-model",
                    phase="primary",
                    success=True,
                    status_code=200,
                    prompt_tokens=120,
                    completion_tokens=45,
                    total_tokens=165,
                    latency_ms=12.5,
                )
            ],
        )


@pytest.fixture(scope="module")
def pg_store():
    if not settings.database_url:
        pytest.skip("DATABASE_URL not configured")
    store = PostgresStore(settings.database_url)
    store.open()
    seed_demo_users(store)
    created_ids: list[str] = []

    orig_create = store.create_case

    def tracked_create(title: str, initial_message: str, case_id: str | None = None, owner_id: str | None = None):
        row = orig_create(title, initial_message, case_id=case_id, owner_id=owner_id)
        created_ids.append(row["id"])
        return row

    store.create_case = tracked_create  # type: ignore[method-assign]
    try:
        yield store
    finally:
        with store.connection() as conn:
            for cid in created_ids:
                conn.execute("DELETE FROM checkpoint_writes WHERE thread_id = %s", (cid,))
                conn.execute("DELETE FROM checkpoint_blobs WHERE thread_id = %s", (cid,))
                conn.execute("DELETE FROM checkpoints WHERE thread_id = %s", (cid,))
                conn.execute("DELETE FROM cases WHERE id = %s", (cid,))
        store.close()


def _make_client(store: PostgresStore, fake_llm: FakeLLM) -> TestClient:
    workflow = IntakeWorkflowService(store=store, llm=fake_llm)
    resolver = ResolutionService(
        store=store,
        llm=fake_llm,
        github_client=GitHubClient(token="dummy", repo="owner/repo"),
    )
    app.dependency_overrides[get_store] = lambda: store
    app.dependency_overrides[get_workflow_service] = lambda: workflow
    app.dependency_overrides[get_resolution_service] = lambda: resolver
    token = create_access_token(
        AuthUser(
            id="user-requester-1",
            username="requester1",
            display_name="Asha Nair",
            role="requester",
        )
    )
    return TestClient(app, headers={"Authorization": f"Bearer {token}"})


def test_calling_restriction_checked_against_docs_and_reclassified_on_new_facts(pg_store: PostgresStore) -> None:
    def script(model_cls, messages, call_idx):
        import json

        payload = json.loads(messages[-1]["content"])
        if model_cls is DuplicateCheckOutput:
            return DuplicateCheckOutput(
                is_duplicate=False,
                matched_case_id=None,
                reason="Different underlying issue from any prior cases.",
            )
        if model_cls is InvestigationPlanOutput:
            return InvestigationPlanOutput(
                doc_paths=["sandbox/docs/calling_compliance.md", "sandbox/config.yaml"],
                code_reads=[{"path": "sandbox/main.py", "start_line": 120, "end_line": 240}],
                sql_queries=[],
                log_queries=["call_blocked"],
            )
        if model_cls is InvestigationVerdictOutput:
            return InvestigationVerdictOutput(
                verdict="intentional_behavior",
                final_category="config_or_operational",
                confidence=0.95,
                expected_behavior="Calls are blocked from 19:00 to 08:00 IST per sandbox/docs/calling_compliance.md.",
                actual_behavior="POST /calls enforces blocked_start=19:00 and blocked_end=08:00 from sandbox/config.yaml.",
                root_cause="Intentional compliance window configured in sandbox/config.yaml lines 1-5.",
                cited_evidence=[
                    {"source": "sandbox/config.yaml:1-5", "detail": "blocked_start 19:00, blocked_end 08:00"},
                ],
                hypothesis=None,
            )
        turn = payload["turn_count"]
        if model_cls is IntakeExtractionOutput:
            if turn == 1:
                return IntakeExtractionOutput(
                    case_title="Calls blocked after 7 PM",
                    new_facts=[{"key": "symptom", "value": "outbound calls blocked at 20:00 IST"}],
                    missing_info=["expected_behavior"],
                    doc_search_query="calling window 19:00 08:00 IST",
                    similar_case_query="outbound call blocked",
                )
            return IntakeExtractionOutput(
                new_facts=[{"key": "requested_change", "value": "extend calling hours to 21:00 IST"}],
                missing_info=[],
                doc_search_query="calling compliance",
            )

        assert any("calling_compliance.md" in d["path"] or "config.yaml" in d["path"] for d in payload["sandbox_docs"])
        if turn == 1:
            return ClassificationDecisionOutput(
                category="config_or_operational",
                confidence=0.68,
                evidence=["sandbox/docs/calling_compliance.md blocks 19:00-08:00 IST"],
                what_would_change="If the user reports calls failing inside 08:00-19:00 IST, this would be a bug.",
                reasoning="Calling restriction matches documented compliance window, confirming whether a policy change is requested.",
                enough_information=False,
                questions=["Are calls blocked only after 19:00 IST, or also during 08:00-19:00 IST?"],
                assistant_message="Our compliance policy blocks calls from 19:00 to 08:00 IST. Are you asking to change that window, or seeing blocks during daytime hours?",
            )
        return ClassificationDecisionOutput(
            category="config_or_operational",
            confidence=0.92,
            evidence=["sandbox/config.yaml sets 19:00-08:00 IST", "User requests extending hours to 21:00 IST"],
            what_would_change="If calls were failing inside 08:00-19:00 IST despite config, it would become a bug.",
            reasoning="Confirmed intentional compliance rule; user requests a configuration change.",
            enough_information=True,
            questions=[],
            assistant_message="Got it — this is a configuration/policy change request rather than a bug.",
        )

    client = _make_client(pg_store, FakeLLM(script))
    try:
        r1 = client.post("/cases", json={"message": "Agents can't call customers at 8 PM IST!"})
        assert r1.status_code == 201
        case1 = r1.json()
        assert case1["status"] == "needs_info"
        assert len(case1["questions"]) == 1
        assert case1["current_classification"]["category"] == "config_or_operational"

        r2 = client.post(
            f"/cases/{case1['case_id']}/messages",
            json={"message": "Daytime calls work fine, we want the evening window extended to 9 PM IST."},
        )
        assert r2.status_code == 200
        case2 = r2.json()
        assert case2["status"] == "resolved"
        assert case2["turn_count"] == 2
        assert case2["questions"] == []
        assert case2["resolution"]["verdict"] == "intentional_behavior"
        assert case2["resolution"]["pr_url"] is None
        assert len(case2["classification_history"]) == 2
        assert case2["classification_history"][0]["is_current"] is False
        assert case2["classification_history"][1]["is_current"] is True

        r_get = client.get(f"/cases/{case1['case_id']}")
        assert r_get.status_code == 200
        assert len(r_get.json()["messages"]) == 5
        assert any(a["event_type"] == "llm_call" and a["model_used"] == "fake-groq-model" for a in r_get.json()["audit_log"])
    finally:
        app.dependency_overrides.clear()


def test_never_reasks_unknown_item_and_enforces_max_5_turns_and_max_2_questions(pg_store: PostgresStore) -> None:
    def script(model_cls, messages, call_idx):
        import json

        payload = json.loads(messages[-1]["content"])
        if model_cls is DuplicateCheckOutput:
            return DuplicateCheckOutput(
                is_duplicate=False,
                matched_case_id=None,
                reason="Different underlying issue from any prior cases.",
            )
        if model_cls is InvestigationPlanOutput:
            return InvestigationPlanOutput(
                doc_paths=["sandbox/docs/calling_compliance.md", "sandbox/config.yaml"],
                code_reads=[{"path": "sandbox/main.py", "start_line": 120, "end_line": 240}],
                sql_queries=[],
                log_queries=["call_blocked"],
            )
        if model_cls is InvestigationVerdictOutput:
            return InvestigationVerdictOutput(
                verdict="intentional_behavior",
                final_category="config_or_operational",
                confidence=0.95,
                expected_behavior="Calls are blocked from 19:00 to 08:00 IST per sandbox/docs/calling_compliance.md.",
                actual_behavior="POST /calls enforces blocked_start=19:00 and blocked_end=08:00 from sandbox/config.yaml.",
                root_cause="Intentional compliance window configured in sandbox/config.yaml lines 1-5.",
                cited_evidence=[
                    {"source": "sandbox/config.yaml:1-5", "detail": "blocked_start 19:00, blocked_end 08:00"},
                ],
                hypothesis=None,
            )
        turn = payload["turn_count"]
        if model_cls is IntakeExtractionOutput:
            if turn == 2:
                return IntakeExtractionOutput(
                    unknown_items=[{"key": "exact_date", "value": "user does not know"}],
                    missing_info=["exact_date", "agent_name"],
                )
            return IntakeExtractionOutput(new_facts=[{"key": f"turn_{turn}", "value": "noted"}])

        # Return 2 questions including one about exact_date (which is unknown) to verify guardrail filtering.
        return ClassificationDecisionOutput(
            category="bug",
            confidence=0.60,
            evidence=["User reported discrepancy"],
            what_would_change="Specific date and payment IDs could confirm exact cause.",
            reasoning="Still gathering details.",
            enough_information=False,
            questions=[
                "What exact date did this happen?",
                f"Turn {turn}: Which agent's total looked off?",
            ],
            assistant_message="Thanks, checking a couple more details.",
        )

    client = _make_client(pg_store, FakeLLM(script))
    try:
        r1 = client.post("/cases", json={"message": "Dashboard numbers look wrong."})
        assert r1.status_code == 201
        cid = r1.json()["case_id"]
        assert len(r1.json()["questions"]) <= 2

        r2 = client.post(f"/cases/{cid}/messages", json={"message": "I don't know the exact date."})
        assert r2.status_code == 200
        # Guardrail must strip question mentioning 'exact date' because exact_date is marked unknown.
        assert all("exact date" not in q.lower() for q in r2.json()["questions"])
        assert len(r2.json()["unknown_items"]) == 1

        for turn_num in (3, 4, 5):
            resp = client.post(f"/cases/{cid}/messages", json={"message": f"Follow up {turn_num}"})
            assert resp.status_code == 200

        r5 = client.get(f"/cases/{cid}").json()
        assert r5["turn_count"] == 5
        assert r5["questions"] == []
        assert r5["status"] == "needs_human"

        # 6th turn must be rejected by the hard 5-turn limit.
        r6 = client.post(f"/cases/{cid}/messages", json={"message": "One more message"})
        assert r6.status_code == 409
    finally:
        app.dependency_overrides.clear()


def test_llm_final_failure_marks_case_needs_human_and_finds_duplicate_via_fts(pg_store: PostgresStore) -> None:
    # First create a seed case for FTS duplicate lookup.
    seed_case = pg_store.create_case(
        title="Reversed payments included in dashboard total",
        initial_message="Reversed payments are being counted in GET /dashboard/collections total",
    )
    pg_store.update_case(seed_case["id"], status="classified", current_category="bug", current_confidence=0.9)

    def failing_script(model_cls, messages, call_idx):
        raise LLMCallFailedError(
            "Both primary and fallback failed",
            attempts=[
                LLMCallAttempt(
                    model_used="openai/gpt-oss-120b",
                    phase="primary",
                    success=False,
                    status_code=429,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    latency_ms=50.0,
                    error="rate limit",
                )
            ],
        )

    client = _make_client(pg_store, FakeLLM(failing_script))
    try:
        # Verify Postgres FTS finds the seeded case cleanly.
        matches = pg_store.search_similar_cases_fts("reversed payments dashboard", exclude_case_id=str(uuid4()))
        assert any(m["case_id"] == seed_case["id"] for m in matches)

        resp = client.post("/cases", json={"message": "Reversed payments appear on dashboard"})
        assert resp.status_code == 201
        data = resp.json()
        assert data["status"] == "needs_human"
        assert data["current_classification"] is None
        assert any(e["event_type"] == "needs_human" for e in data["audit_log"])
    finally:
        app.dependency_overrides.clear()


def test_duplicate_check_step_returns_matched_case_and_reason(pg_store: PostgresStore) -> None:
    existing = pg_store.create_case(
        title="Reversed payments included in collections total",
        initial_message="GET /dashboard/collections includes reversed payments instead of only success.",
    )
    pg_store.update_case(existing["id"], status="classified", current_category="bug", current_confidence=0.92)

    seen_models: list[str] = []

    def script(model_cls, messages, call_idx):
        seen_models.append(model_cls.__name__)
        if model_cls is IntakeExtractionOutput:
            return IntakeExtractionOutput(
                case_title="Reversed transactions in dashboard total",
                new_facts=[{"key": "symptom", "value": "reversed payments counted in collections total"}],
                doc_search_query="dashboard metrics reversed",
                similar_case_query="reversed payments collections total",
            )
        if model_cls is DuplicateCheckOutput:
            return DuplicateCheckOutput(
                is_duplicate=True,
                matched_case_id=existing["id"],
                reason="Same symptom (inflated collections total) and same likely cause (reversed payments counted).",
            )
        return ClassificationDecisionOutput(
            category="duplicate",
            confidence=0.93,
            evidence=[f"Matches {existing['id']}", "Same symptom and cause"],
            what_would_change="If the report concerned a different payment status or cause, it would be a separate bug.",
            reasoning="Confirmed duplicate of existing tracked bug.",
            duplicate_of_case_id=existing["id"],
            enough_information=True,
            questions=[],
            assistant_message="This matches an already tracked issue.",
        )

    client = _make_client(pg_store, FakeLLM(script))
    try:
        resp = client.post("/cases", json={"message": "Reversed payments are still counted on dashboard"})
        assert resp.status_code == 201
        data = resp.json()
        assert seen_models == [
            "IntakeExtractionOutput",
            "DuplicateCheckOutput",
            "ClassificationDecisionOutput",
        ]
        assert data["current_classification"]["category"] == "duplicate"
        assert data["current_classification"]["duplicate_of_case_id"] == existing["id"]
        assert data["duplicate_check"]["is_duplicate"] is True
        assert data["duplicate_check"]["matched_case_id"] == existing["id"]
        assert "Same symptom" in data["duplicate_check"]["reason"]
    finally:
        app.dependency_overrides.clear()


def test_eval_isolation_preserves_non_eval_cases(pg_store: PostgresStore) -> None:
    user_case = pg_store.create_case(
        title="Production user complaint",
        initial_message="Non-eval user case must survive eval cleanup.",
    )
    eval_case = pg_store.create_case(
        title="Eval run temp case",
        initial_message="Temp eval run case.",
        case_id=f"evalrun-{uuid4().hex[:8]}",
    )
    ref_case = pg_store.create_case(
        title="Eval ref case",
        initial_message="Temp eval ref case.",
        case_id=f"eval-ref-{uuid4().hex[:8]}",
    )

    cleanup_eval_data(pg_store, [ref_case["id"]])

    assert pg_store.get_case(user_case["id"]) is not None
    assert pg_store.get_case(eval_case["id"]) is None
    assert pg_store.get_case(ref_case["id"]) is None
