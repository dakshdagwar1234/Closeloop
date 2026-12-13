"""Step 4 unit/integration tests with fake LLM for auth, roles, ownership, PRD versioning, conflicts, approval, follow-ups, and confirm/reopen."""

import json
from typing import Any

from fastapi.testclient import TestClient
import pytest

from backend.auth import seed_demo_users
from backend.config import settings
from backend.db import PostgresStore
from backend.ratelimit import llm_rate_limiter
from backend.github_client import GitHubClient
from backend.graph import IntakeWorkflowService
from backend.llm import LLMCallAttempt, LLMResult
from backend.main import (
    app,
    get_prd_service,
    get_resolution_service,
    get_store,
    get_workflow_service,
)
from backend.prd import PRDService
from backend.resolver import ResolutionService
from backend.schemas import (
    ClassificationDecisionOutput,
    ConflictDetectionLLMOutput,
    DuplicateCheckOutput,
    IntakeExtractionOutput,
    PRDDraftLLMOutput,
)


class FakeStep4LLM:
    def __init__(self, script_fn) -> None:
        self._script_fn = script_fn
        self.calls: list[str] = []

    def structured_call(
        self,
        *,
        messages: list[dict[str, str]],
        response_model: Any,
        max_completion_tokens: int = 1100,
    ) -> LLMResult:
        self.calls.append(response_model.__name__)
        out = self._script_fn(response_model, messages, len(self.calls))
        return LLMResult(
            data=out,
            model_used="fake-groq-model",
            prompt_tokens=140,
            completion_tokens=70,
            total_tokens=210,
            latency_ms=11.0,
            used_fallback=False,
            attempts=[
                LLMCallAttempt(
                    model_used="fake-groq-model",
                    phase="primary",
                    success=True,
                    status_code=200,
                    prompt_tokens=140,
                    completion_tokens=70,
                    total_tokens=210,
                    latency_ms=11.0,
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


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_auth_login_forbids_role_choice_and_enforces_unauthenticated_401(pg_store: PostgresStore) -> None:
    app.dependency_overrides[get_store] = lambda: pg_store
    try:
        client = TestClient(app)
        # Unauthenticated requests rejected across endpoints.
        assert client.get("/cases").status_code == 401
        assert client.post("/cases", json={"message": "hello"}).status_code == 401
        assert client.post("/follow-ups/run").status_code == 401
        assert client.get("/notifications").status_code == 401

        # Users cannot choose their own role on login.
        bad_login = client.post(
            "/auth/login",
            json={"username": "requester1", "password": "requester123", "role": "admin"},
        )
        assert bad_login.status_code == 422

        # Valid login returns role strictly from DB.
        r = client.post("/auth/login", json={"username": "requester1", "password": "requester123"})
        assert r.status_code == 200
        assert r.json()["user"]["role"] == "requester"
    finally:
        app.dependency_overrides.clear()


def test_full_prd_versioning_conflicts_approval_tickets_followups_and_reopen(pg_store: PostgresStore) -> None:
    prd_calls = 0

    def script(model_cls, messages, call_idx):
        nonlocal prd_calls
        payload = json.loads(messages[-1]["content"])
        if model_cls is IntakeExtractionOutput:
            return IntakeExtractionOutput(
                case_title="AI productivity assistant for collections agents",
                new_facts=[{"key": "requested_solution", "value": "AI to improve agent productivity"}],
                missing_info=["business_problem", "users", "current_process", "baseline"],
            )
        if model_cls is DuplicateCheckOutput:
            return DuplicateCheckOutput(is_duplicate=False, matched_case_id=None, reason="New feature request.")
        if model_cls is ClassificationDecisionOutput:
            return ClassificationDecisionOutput(
                category="feature",
                confidence=0.9,
                evidence=["No AI productivity capability exists in sandbox"],
                what_would_change="If an existing screen only needed layout tweaks, enhancement.",
                reasoning="New capability request.",
                enough_information=True,
                questions=[],
                assistant_message="Classified as feature; ready for PRD discovery.",
            )
        if model_cls is PRDDraftLLMOutput:
            prd_calls += 1
            if prd_calls == 1:
                return PRDDraftLLMOutput(
                    discovery_questions=[
                        "What specific bottleneck slows agents down today?",
                        "How many calls per hour do agents handle today (baseline)?",
                    ],
                    existing_capabilities=["POST /calls outbound dialing with 19:00-08:00 IST check"],
                    alternatives=[
                        {"option": "Template-based call scripts", "pros": "Fast, no LLM latency", "cons": "Static"},
                        {"option": "AI post-call summary & next-step hints", "pros": "Reduces wrap-up time", "cons": "API cost"},
                    ],
                    prd={
                        "problem": "TBD",
                        "users": "Collections agents (exact team size TBD)",
                        "current_process": "TBD",
                        "baseline": "TBD",
                        "scope": ["Post-call wrap-up assistance"],
                        "out_of_scope": ["Auto-dialing without agent approval"],
                        "requirements": [
                            {
                                "id": "REQ-1",
                                "text": "Generate editable call wrap-up notes without overriding compliance rules.",
                                "source": "requester1",
                                "priority": "must",
                                "status": "agreed",
                            }
                        ],
                        "edge_cases": ["Calls blocked during 19:00-08:00 IST"],
                        "open_questions": ["What is the current average wrap-up time baseline?"],
                        "acceptance_criteria": ["TBD"],
                        "metrics": ["TBD"],
                    },
                )
            if prd_calls == 2:
                # Version 2 adds details while preserving agreed REQ-1 (and even if LLM omits REQ-1, guardrail preserves it!).
                return PRDDraftLLMOutput(
                    discovery_questions=[],
                    existing_capabilities=["POST /calls outbound dialing with 19:00-08:00 IST check"],
                    alternatives=[
                        {"option": "AI post-call summary & next-step hints", "pros": "Reduces wrap-up time", "cons": "API cost"},
                    ],
                    prd={
                        "problem": "Agents spend too long writing manual call summaries after each call.",
                        "users": "North and West collections agents",
                        "current_process": "Agents type notes manually into CRM after hanging up.",
                        "baseline": "4 minutes average wrap-up per call",
                        "scope": ["Post-call wrap-up assistance", "Exportable daily summary"],
                        "out_of_scope": ["Auto-dialing without agent approval"],
                        "requirements": [
                            {
                                "id": "REQ-2",
                                "text": "Display call wrap-up draft within 3 seconds of call completion.",
                                "source": "requester1",
                                "priority": "should",
                                "status": "proposed",
                            }
                        ],
                        "edge_cases": ["Calls blocked during 19:00-08:00 IST"],
                        "open_questions": [],
                        "acceptance_criteria": ["Wrap-up time reduced from 4 minutes baseline"],
                        "metrics": ["Average wrap-up duration in seconds"],
                    },
                )
            # Version 3 after conflict resolution
            return PRDDraftLLMOutput(
                discovery_questions=[],
                existing_capabilities=["POST /calls outbound dialing"],
                alternatives=[{"option": "Role-gated summary storage", "pros": "Compliant", "cons": "Extra ACL"}],
                prd={
                    "problem": "Agents spend too long writing manual call summaries after each call.",
                    "users": "North and West collections agents",
                    "current_process": "Agents type notes manually into CRM after hanging up.",
                    "baseline": "4 minutes average wrap-up per call",
                    "scope": ["Post-call wrap-up assistance", "30-day audit retention"],
                    "out_of_scope": ["Auto-dialing without agent approval"],
                    "requirements": [
                        {
                            "id": "REQ-1",
                            "text": "Generate editable call wrap-up notes without overriding compliance rules.",
                            "source": "requester1",
                            "priority": "must",
                            "status": "agreed",
                        },
                        {
                            "id": "REQ-2",
                            "text": "Display call wrap-up draft within 3 seconds of call completion.",
                            "source": "requester1",
                            "priority": "should",
                            "status": "agreed",
                        },
                        {
                            "id": "REQ-3",
                            "text": "Retain call summaries for 30 days with PII masking.",
                            "source": "conflict_resolution",
                            "priority": "must",
                            "status": "agreed",
                        },
                    ],
                    "edge_cases": ["Calls blocked during 19:00-08:00 IST"],
                    "open_questions": [],
                    "acceptance_criteria": ["Wrap-up time reduced from 4 minutes baseline"],
                    "metrics": ["Average wrap-up duration in seconds"],
                },
            )
        if model_cls is ConflictDetectionLLMOutput:
            stmt = payload["new_stakeholder"]["statement"]
            if "never store" in stmt.lower():
                return ConflictDetectionLLMOutput(
                    has_conflict=True,
                    topic="Call summary retention",
                    existing_author_name="Meera Iyer (Finance Lead)",
                    existing_position_text="Retain AI call summaries for 90 days for audit.",
                    proposed_options=[
                        {"option": "30-day masked retention", "impact": "Balances audit and privacy"},
                        {"option": "No persistence", "impact": "Minimizes data risk"},
                    ],
                )
            return ConflictDetectionLLMOutput(
                has_conflict=False,
                topic="Call summary retention",
                proposed_options=[],
            )
        raise AssertionError(f"Unexpected model: {model_cls}")

    llm = FakeStep4LLM(script)
    app.dependency_overrides[get_store] = lambda: pg_store
    app.dependency_overrides[get_workflow_service] = lambda: IntakeWorkflowService(store=pg_store, llm=llm)
    app.dependency_overrides[get_prd_service] = lambda: PRDService(store=pg_store, llm=llm)
    app.dependency_overrides[get_resolution_service] = lambda: ResolutionService(
        store=pg_store,
        llm=llm,
        github_client=GitHubClient(token="dummy", repo="o/r"),
    )

    try:
        client = TestClient(app)
        h_req1 = _login(client, "requester1", "requester123")
        h_req2 = _login(client, "requester2", "requester123")
        h_sh1 = _login(client, "stakeholder1", "stakeholder123")
        h_sh2 = _login(client, "stakeholder2", "stakeholder123")
        h_eng = _login(client, "engineer1", "engineer123")
        h_adm = _login(client, "admin1", "admin123")

        # 1. Requester1 creates feature case
        c_resp = client.post(
            "/cases",
            headers=h_req1,
            json={"message": "We need AI to improve agent productivity"},
        )
        assert c_resp.status_code == 201
        cid = c_resp.json()["case_id"]
        assert c_resp.json()["owner_id"] == "user-requester-1"

        # Ownership check: requester2 cannot access or mutate requester1's case
        assert client.get(f"/cases/{cid}", headers=h_req2).status_code == 403
        assert client.post(f"/cases/{cid}/messages", headers=h_req2, json={"message": "hi"}).status_code == 403
        assert client.post(f"/cases/{cid}/prd", headers=h_req2, json={}).status_code == 403
        assert client.post(f"/cases/{cid}/confirm", headers=h_req2, json={}).status_code == 403

        # 2. PRD v1 (unknowns stay TBD)
        p1 = client.post(f"/cases/{cid}/prd", headers=h_req1, json={})
        assert p1.status_code == 200
        v1 = p1.json()
        assert v1["version_number"] == 1
        assert v1["content"]["baseline"] == "TBD"
        assert all(
            "Proposed - needs stakeholder confirmation" in m for m in v1["content"]["metrics"]
        )
        assert all(
            "Proposed - needs stakeholder confirmation" in ac
            for ac in v1["content"]["acceptance_criteria"]
        )
        assert all(
            "Proposed - needs stakeholder confirmation" in ec
            for ec in v1["content"]["edge_cases"]
        )
        assert len(v1["alternatives"]) == 2

        # 3. PRD v2 with new info -> diff computed & agreed REQ-1 preserved even when omitted by LLM
        p2 = client.post(
            f"/cases/{cid}/prd",
            headers=h_req1,
            json={"additional_context": "Agents take 4 minutes per call typing notes manually."},
        )
        assert p2.status_code == 200
        v2 = p2.json()
        assert v2["version_number"] == 2
        assert "baseline" in v2["diff_from_previous"]["changed_fields"]
        req_ids_v2 = {r["id"] for r in v2["content"]["requirements"]}
        assert "REQ-1" in req_ids_v2
        assert "REQ-2" in req_ids_v2

        # 4. Stakeholder conflict flow
        # Requester/engineer cannot submit stakeholder feedback or approve
        assert client.post(f"/cases/{cid}/prd/feedback", headers=h_req1, json={"statement": "test"}).status_code == 403
        assert client.post(f"/cases/{cid}/prd/approve", headers=h_req1, json={"version": 2}).status_code == 403
        assert client.post(f"/cases/{cid}/prd/approve", headers=h_eng, json={"version": 2}).status_code == 403
        assert client.post(f"/cases/{cid}/prd/approve", headers=h_adm, json={"version": 2}).status_code == 403

        # Stakeholder1 submits position A (no conflict -> updates PRD or records statement; bump fake counter via statement)
        # Note: in our fake script, prd_calls==3 produces v3, so let's test contradiction directly after stakeholder1 records!
        # Wait: first feedback without conflict creates v3, OR test contradiction on stakeholder2!
        # Let's reset prd_calls or note v3 was created for non-conflicting stakeholder1 feedback:
        fb1 = client.post(
            f"/cases/{cid}/prd/feedback",
            headers=h_sh1,
            json={"statement": "Retain AI call summaries for 90 days for finance audit.", "topic": "Call summary retention"},
        )
        assert fb1.status_code == 200
        assert fb1.json()["conflict_detected"] is False
        latest_ver = fb1.json()["prd_version"]["version_number"]

        fb2 = client.post(
            f"/cases/{cid}/prd/feedback",
            headers=h_sh2,
            json={"statement": "Never store AI call summaries for privacy.", "topic": "Call summary retention"},
        )
        assert fb2.status_code == 200
        assert fb2.json()["conflict_detected"] is True
        conflict = fb2.json()["conflict"]
        assert conflict["status"] == "open"
        assert conflict["position_a_author_name"] == "Meera Iyer (Finance Lead)"
        assert conflict["position_b_author_name"] == "Vikram Rao (Ops Lead)"

        # Approval is BLOCKED while conflict is open (409 Conflict)
        blocked_approve = client.post(
            f"/cases/{cid}/prd/approve",
            headers=h_sh1,
            json={"version": latest_ver},
        )
        assert blocked_approve.status_code == 409

        # Requester cannot resolve conflict
        assert (
            client.post(
                f"/cases/{cid}/prd/conflicts/{conflict['id']}/resolve",
                headers=h_req1,
                json={"chosen_option": "30-day masked retention", "decision": "Use 30-day masked", "reason": "Balance"},
            ).status_code
            == 403
        )

        # Stakeholder resolves conflict with reason -> creates new PRD version
        res_conf = client.post(
            f"/cases/{cid}/prd/conflicts/{conflict['id']}/resolve",
            headers=h_sh1,
            json={
                "chosen_option": "30-day masked retention",
                "decision": "Retain masked summaries for 30 days",
                "reason": "Satisfies audit compliance while masking PII",
            },
        )
        assert res_conf.status_code == 200
        assert res_conf.json()["conflict"]["status"] == "resolved"
        approved_ver = res_conf.json()["prd_version"]["version_number"]

        # 5. Stakeholder approves specific version -> creates linked tickets ONCE (idempotent)
        app1 = client.post(
            f"/cases/{cid}/prd/approve",
            headers=h_sh1,
            json={"version": approved_ver, "notes": "Approved for sprint"},
        )
        assert app1.status_code == 200
        assert app1.json()["idempotent_replay"] is False
        tickets = app1.json()["tickets"]
        assert len(tickets) >= 1
        assert all(len(t["requirement_ids"]) >= 1 for t in tickets)

        app2 = client.post(
            f"/cases/{cid}/prd/approve",
            headers=h_sh2,
            json={"version": approved_ver},
        )
        assert app2.status_code == 200
        assert app2.json()["idempotent_replay"] is True
        assert len(app2.json()["tickets"]) == len(tickets)

        # 6. Engineer updates ticket blocker, runs follow-ups, requester receives notifications, reopens, then confirms
        first_tkt = tickets[0]["id"]
        assert client.patch(f"/tickets/{first_tkt}", headers=h_req1, json={"status": "in_progress"}).status_code == 403

        blk = client.patch(
            f"/tickets/{first_tkt}",
            headers=h_eng,
            json={"status": "blocked", "blocker_reason": "Waiting on CRM webhook creds"},
        )
        assert blk.status_code == 200
        assert blk.json()["status"] == "blocked"

        fu = client.post("/follow-ups/run", headers=h_eng)
        assert fu.status_code == 200
        assert fu.json()["notifications_created"] >= 1

        notifs = client.get("/notifications", headers=h_req1).json()
        assert any(n["notification_type"] == "blocker_alert" for n in notifs)

        for t in tickets:
            done_resp = client.patch(f"/tickets/{t['id']}", headers=h_eng, json={"status": "done"})
            assert done_resp.status_code == 200

        # Non-requester cannot confirm/reopen; requester reopens with reason then confirms
        assert client.post(f"/cases/{cid}/reopen", headers=h_eng, json={"reason": "bad"}).status_code == 403
        reopen = client.post(
            f"/cases/{cid}/reopen",
            headers=h_req1,
            json={"reason": "Draft notes missing call duration field"},
        )
        assert reopen.status_code == 200
        assert reopen.json()["status"] == "reopened"

        conf = client.post(f"/cases/{cid}/confirm", headers=h_req1, json={"notes": "Verified in staging"})
        assert conf.status_code == 200
        assert conf.json()["status"] == "confirmed"
        audit_types = {e["event_type"] for e in conf.json()["audit_log"]}
        assert {"prd_version_created", "conflict_detected", "conflict_resolved", "prd_approved", "tickets_created", "ticket_updated", "case_reopened", "solution_confirmed"}.issubset(audit_types)
    finally:
        app.dependency_overrides.clear()


def test_bug_case_uses_same_confirm_and_reopen_flow(pg_store: PostgresStore) -> None:
    app.dependency_overrides[get_store] = lambda: pg_store
    try:
        client = TestClient(app)
        h_req1 = _login(client, "requester1", "requester123")
        h_req2 = _login(client, "requester2", "requester123")

        bug_case = pg_store.create_case(
            title="Bug case confirm/reopen check",
            initial_message="Dashboard total wrong",
            owner_id="user-requester-1",
        )
        pg_store.update_case(bug_case["id"], status="resolved", current_category="bug", current_confidence=0.95)

        assert client.post(f"/cases/{bug_case['id']}/reopen", headers=h_req2, json={"reason": "not mine"}).status_code == 403

        r1 = client.post(
            f"/cases/{bug_case['id']}/reopen",
            headers=h_req1,
            json={"reason": "Reversed payments still visible on Dec 11"},
        )
        assert r1.status_code == 200
        assert r1.json()["status"] == "reopened"

        r2 = client.post(f"/cases/{bug_case['id']}/confirm", headers=h_req1, json={"notes": "Looks good now"})
        assert r2.status_code == 200
        assert r2.json()["status"] == "confirmed"
    finally:
        app.dependency_overrides.clear()


def test_llm_endpoint_rate_limit_and_cors_headers(pg_store: PostgresStore, monkeypatch) -> None:
    app.dependency_overrides[get_store] = lambda: pg_store
    llm_rate_limiter.reset()
    monkeypatch.setattr(settings, "llm_rate_limit_per_minute", 2)
    try:
        client = TestClient(app)
        h_req1 = _login(client, "requester1", "requester123")

        cors_resp = client.options(
            "/cases",
            headers={
                "Origin": "https://closeloop-demo.vercel.app",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert cors_resp.status_code == 200
        assert cors_resp.headers.get("access-control-allow-origin") == "https://closeloop-demo.vercel.app"

        # Rate limiter dependency triggers 429 on the 3rd LLM request within 60s.
        for _ in range(2):
            # Hit /cases/nonexistent/prd (runs rate limiter before 404).
            r = client.post("/cases/nonexistent/prd", headers=h_req1, json={})
            assert r.status_code == 404

        blocked = client.post("/cases/nonexistent/prd", headers=h_req1, json={})
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers
    finally:
        llm_rate_limiter.reset()
        app.dependency_overrides.clear()
