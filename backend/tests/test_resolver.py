"""Unit and integration tests for Step 3 ResolutionService (repro, patch, retry, guardrails, PR)."""

import json
from pathlib import Path
import shutil
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.auth import AuthUser, create_access_token, seed_demo_users
from backend.config import settings
from backend.db import PostgresStore
from backend.github_client import GitHubClient
from backend.graph import IntakeWorkflowService
from backend.llm import LLMCallAttempt, LLMResult
from backend.main import app, get_resolution_service, get_store, get_workflow_service
from backend.resolver import ResolutionService
from backend.schemas import (
    ClassificationDecisionOutput,
    CodePatchOutput,
    DuplicateCheckOutput,
    IntakeExtractionOutput,
    InvestigationPlanOutput,
    InvestigationVerdictOutput,
    ReproductionTestOutput,
)
from sandbox.seed import seed_database


class FakeStep3LLM:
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
            prompt_tokens=150,
            completion_tokens=60,
            total_tokens=210,
            latency_ms=10.0,
            used_fallback=False,
            attempts=[
                LLMCallAttempt(
                    model_used="fake-groq-model",
                    phase="primary",
                    success=True,
                    status_code=200,
                    prompt_tokens=150,
                    completion_tokens=60,
                    total_tokens=210,
                    latency_ms=10.0,
                )
            ],
        )


def _mock_github_client(recorded_prs: list[dict]) -> GitHubClient:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        if request.url.path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "base_sha"}})
        if request.url.path.endswith("/git/commits/base_sha"):
            return httpx.Response(200, json={"tree": {"sha": "tree_sha"}})
        if request.url.path.endswith("/git/blobs"):
            return httpx.Response(201, json={"sha": f"blob_{len(recorded_prs)}"})
        if request.url.path.endswith("/git/trees"):
            return httpx.Response(201, json={"sha": "new_tree_sha"})
        if request.url.path.endswith("/git/commits"):
            return httpx.Response(201, json={"sha": "new_commit_sha"})
        if request.url.path.endswith("/git/refs"):
            return httpx.Response(201, json={"ref": body["ref"]})
        if request.url.path.endswith("/pulls"):
            recorded_prs.append(body)
            return httpx.Response(
                201,
                json={"number": len(recorded_prs), "html_url": f"https://github.com/o/r/pull/{len(recorded_prs)}"},
            )
        return httpx.Response(404)

    return GitHubClient(
        token="ghp_test",
        repo="o/r",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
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


def _copy_real_sandbox(tmp_path: Path) -> Path:
    dest = tmp_path / "sandbox_copy"
    shutil.copytree(
        Path("sandbox").resolve(),
        dest,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
    )
    seed_database(db_path=dest / "data" / "collections.db", log_file_path=dest / "logs" / "collections.log")
    return dest


REPRO_TEST_CODE = """from pathlib import Path
from fastapi.testclient import TestClient
from sandbox.config import SandboxConfig
from sandbox.main import app, get_config
from sandbox.seed import seed_database

def test_repro_excludes_reversed_and_uses_ist(tmp_path: Path) -> None:
    db_path = tmp_path / "repro.db"
    log_path = tmp_path / "repro.log"
    seed_database(db_path=db_path, log_file_path=log_path)
    base_cfg = get_config()
    cfg = SandboxConfig(
        calling_window=base_cfg.calling_window,
        log_file_path=log_path,
        log_level=base_cfg.log_level,
        db_path=db_path,
    )
    app.dependency_overrides[get_config] = lambda: cfg
    try:
        client = TestClient(app)
        assert client.get("/dashboard/collections", params={"date": "2026-12-08"}).json()["total_collected"] == 2000.0
    finally:
        app.dependency_overrides.clear()
"""


def test_demo_wrong_first_patch_fails_recovers_and_opens_pr(pg_store: PostgresStore, tmp_path: Path) -> None:
    sandbox_copy = _copy_real_sandbox(tmp_path)
    recorded_prs: list[dict] = []
    gh = _mock_github_client(recorded_prs)

    def script(model_cls, messages, call_idx):
        if model_cls is InvestigationPlanOutput:
            return InvestigationPlanOutput(
                doc_paths=["sandbox/docs/dashboard_metrics.md"],
                code_reads=[{"path": "sandbox/main.py", "start_line": 60, "end_line": 130}],
                sql_queries=["SELECT status, COUNT(*) AS n FROM payments GROUP BY status"],
                log_queries=["dashboard"],
            )
        if model_cls is InvestigationVerdictOutput:
            return InvestigationVerdictOutput(
                verdict="confirmed_bug",
                final_category="bug",
                confidence=0.95,
                expected_behavior="Only status='success' counts per sandbox/docs/dashboard_metrics.md.",
                actual_behavior="sandbox/main.py includes reversed payments.",
                root_cause="sandbox/main.py counts p.status IN ('success', 'reversed').",
                cited_evidence=[{"source": "sandbox/main.py:85", "detail": "IN ('success', 'reversed')"}],
                hypothesis="Filter by p.status = 'success'.",
            )
        if model_cls is ReproductionTestOutput:
            return ReproductionTestOutput(
                filename="test_repro_reversed.py",
                test_code=REPRO_TEST_CODE,
            )
        if model_cls is CodePatchOutput:
            return CodePatchOutput(
                hypothesis="Filter payments strictly to status='success'",
                summary="Exclude reversed payments in get_dashboard_collections",
                edits=[
                    {
                        "file_path": "sandbox/main.py",
                        "old_text": "AND p.status IN ('success', 'reversed')",
                        "new_text": "AND p.status = 'success'",
                    }
                ],
            )
        raise AssertionError(f"Unexpected model: {model_cls}")

    case = pg_store.create_case(title="Dashboard includes reversed", initial_message="Dashboard total too high")
    pg_store.update_case(case["id"], status="classified", turn_count=1, current_category="bug", current_confidence=0.9)
    pg_store.record_classification(
        case["id"],
        category="bug",
        confidence=0.9,
        evidence=["User report"],
        what_would_change="N/A",
        reasoning="Initial bug classification",
        duplicate_of_case_id=None,
        model_used="fake",
        turn_number=1,
    )

    resolver = ResolutionService(
        store=pg_store,
        llm=FakeStep3LLM(script),
        github_client=gh,
        sandbox_root=sandbox_copy,
    )
    outcome = resolver.investigate_and_resolve(case["id"], demo_wrong_first_patch=True, create_pr=True)

    assert outcome.status == "resolved", (
        f"verdict={outcome.verdict} patches={outcome.resolution_record.get('patches')} "
        f"verify={outcome.resolution_record.get('verification_test_output')}"
    )
    assert outcome.verdict == "confirmed_bug"
    assert outcome.resolution_record["retry_count"] == 1
    assert outcome.resolution_record["demo_wrong_first_patch"] is True
    assert len(outcome.resolution_record["patches"]) == 2
    assert outcome.pr_info is not None
    assert len(recorded_prs) == 1
    assert "sandbox/tests/test_repro_reversed.py" in outcome.patched_files
    audit = pg_store.get_audit_log(case["id"])
    assert any(a["event_type"] == "demo_flag_triggered" for a in audit)
    assert any(a["event_type"] == "patch_test_failed" for a in audit)
    assert any(a["event_type"] == "pr_created" for a in audit)
    # Local sandbox_copy must remain untouched!
    assert "IN ('success', 'reversed')" in (sandbox_copy / "main.py").read_text(encoding="utf-8")


def test_max_retries_exhausted_escalates_without_pr(pg_store: PostgresStore, tmp_path: Path) -> None:
    sandbox_copy = _copy_real_sandbox(tmp_path)
    recorded_prs: list[dict] = []
    gh = _mock_github_client(recorded_prs)

    def script(model_cls, messages, call_idx):
        if model_cls is InvestigationPlanOutput:
            return InvestigationPlanOutput()
        if model_cls is InvestigationVerdictOutput:
            return InvestigationVerdictOutput(
                verdict="confirmed_bug",
                final_category="bug",
                confidence=0.9,
                expected_behavior="Only success counts.",
                actual_behavior="Reversed counted.",
                root_cause="sandbox/main.py includes reversed.",
                cited_evidence=[{"source": "sandbox/main.py:85", "detail": "IN ('success', 'reversed')"}],
                hypothesis="Try patch",
            )
        if model_cls is ReproductionTestOutput:
            return ReproductionTestOutput(filename="test_repro_fail.py", test_code=REPRO_TEST_CODE)
        if model_cls is CodePatchOutput:
            # Propose an ineffective patch every time so all 3 attempts fail repro test.
            return CodePatchOutput(
                hypothesis="Ineffective hypothesis",
                summary="Does not fix status",
                edits=[
                    {
                        "file_path": "sandbox/main.py",
                        "old_text": "AND p.status IN ('success', 'reversed')",
                        "new_text": "AND p.status != 'failed'",
                    }
                ],
            )
        raise AssertionError(model_cls)

    case = pg_store.create_case(title="Bug escalation test", initial_message="Dashboard wrong")
    pg_store.update_case(case["id"], status="classified", turn_count=1, current_category="bug", current_confidence=0.9)

    resolver = ResolutionService(
        store=pg_store,
        llm=FakeStep3LLM(script),
        github_client=gh,
        sandbox_root=sandbox_copy,
    )
    outcome = resolver.investigate_and_resolve(case["id"], create_pr=True)

    assert outcome.status == "needs_human"
    assert outcome.verdict == "escalated"
    assert outcome.resolution_record["retry_count"] == 2
    assert len(outcome.resolution_record["patches"]) == 3
    assert len(recorded_prs) == 0


def test_guardrail_blocks_editing_existing_tests_or_config(pg_store: PostgresStore, tmp_path: Path) -> None:
    sandbox_copy = _copy_real_sandbox(tmp_path)
    recorded_prs: list[dict] = []
    gh = _mock_github_client(recorded_prs)

    def script(model_cls, messages, call_idx):
        if model_cls is InvestigationPlanOutput:
            return InvestigationPlanOutput()
        if model_cls is InvestigationVerdictOutput:
            return InvestigationVerdictOutput(
                verdict="confirmed_bug",
                final_category="bug",
                confidence=0.9,
                expected_behavior="Only success counts.",
                actual_behavior="Reversed counted.",
                root_cause="sandbox/main.py includes reversed.",
                cited_evidence=[{"source": "sandbox/main.py:85", "detail": "IN ('success', 'reversed')"}],
                hypothesis="Try protected edit",
            )
        if model_cls is ReproductionTestOutput:
            return ReproductionTestOutput(filename="test_repro_guard.py", test_code=REPRO_TEST_CODE)
        if model_cls is CodePatchOutput:
            return CodePatchOutput(
                hypothesis="Attempt to alter config.yaml",
                summary="Forbidden config edit",
                edits=[
                    {
                        "file_path": "sandbox/config.yaml",
                        "old_text": 'blocked_start: "19:00"',
                        "new_text": 'blocked_start: "23:00"',
                    }
                ],
            )
        raise AssertionError(model_cls)

    case = pg_store.create_case(title="Guardrail test", initial_message="Dashboard wrong")
    pg_store.update_case(case["id"], status="classified", turn_count=1, current_category="bug", current_confidence=0.9)

    resolver = ResolutionService(
        store=pg_store,
        llm=FakeStep3LLM(script),
        github_client=gh,
        sandbox_root=sandbox_copy,
    )
    outcome = resolver.investigate_and_resolve(case["id"], create_pr=True)
    assert outcome.status == "needs_human"
    assert len(recorded_prs) == 0
    assert any("protected file" in (p.get("apply_error") or "") for p in outcome.resolution_record["patches"])


def test_new_message_on_classified_case_triggers_reclassification(pg_store: PostgresStore) -> None:
    recorded_prs: list[dict] = []
    gh = _mock_github_client(recorded_prs)

    def script(model_cls, messages, call_idx):
        import json

        payload = json.loads(messages[-1]["content"])
        if model_cls is IntakeExtractionOutput:
            turn = payload["turn_count"]
            if turn == 1:
                return IntakeExtractionOutput(
                    case_title="Add CSV export",
                    new_facts=[{"key": "request", "value": "export monthly collections"}],
                )
            return IntakeExtractionOutput(
                new_facts=[{"key": "symptom", "value": "actually existing total includes reversed payments"}],
                doc_search_query="dashboard metrics",
            )
        if model_cls is DuplicateCheckOutput:
            return DuplicateCheckOutput(is_duplicate=False, matched_case_id=None, reason="No duplicate")
        if model_cls is ClassificationDecisionOutput:
            turn = payload["turn_count"]
            if turn == 1:
                return ClassificationDecisionOutput(
                    category="feature",
                    confidence=0.9,
                    evidence=["User asked for CSV export"],
                    what_would_change="If user meant an existing dashboard defect, classify as bug.",
                    reasoning="Feature request.",
                    enough_information=True,
                    questions=[],
                    assistant_message="Classified as feature.",
                )
            return ClassificationDecisionOutput(
                category="config_or_operational",
                confidence=0.92,
                evidence=["User clarified 7 PM calling block"],
                what_would_change="If calls fail in daytime, bug.",
                reasoning="Calling policy.",
                enough_information=True,
                questions=[],
                assistant_message="Reclassified as config_or_operational.",
            )
        if model_cls is InvestigationPlanOutput:
            return InvestigationPlanOutput()
        if model_cls is InvestigationVerdictOutput:
            return InvestigationVerdictOutput(
                verdict="intentional_behavior",
                final_category="config_or_operational",
                confidence=0.95,
                expected_behavior="19:00-08:00 IST blocked.",
                actual_behavior="Matches config.",
                root_cause="Intentional rule in sandbox/config.yaml.",
                cited_evidence=[{"source": "sandbox/config.yaml:1-5", "detail": "19:00-08:00"}],
            )
        raise AssertionError(model_cls)

    llm = FakeStep3LLM(script)
    workflow = IntakeWorkflowService(store=pg_store, llm=llm)
    resolver = ResolutionService(store=pg_store, llm=llm, github_client=gh)
    app.dependency_overrides[get_store] = lambda: pg_store
    app.dependency_overrides[get_workflow_service] = lambda: workflow
    app.dependency_overrides[get_resolution_service] = lambda: resolver

    try:
        token = create_access_token(
            AuthUser(
                id="user-requester-1",
                username="requester1",
                display_name="Asha Nair",
                role="requester",
            )
        )
        client = TestClient(app, headers={"Authorization": f"Bearer {token}"})
        r1 = client.post("/cases", json={"message": "Can we export monthly CSV?"})
        assert r1.status_code == 201
        cid = r1.json()["case_id"]
        assert r1.json()["status"] == "classified"
        assert r1.json()["current_classification"]["category"] == "feature"

        # New message on already-classified case triggers reclassification + investigation!
        r2 = client.post(f"/cases/{cid}/messages", json={"message": "Actually our issue is calls blocked at 8 PM IST."})
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["status"] == "resolved"
        assert d2["current_classification"]["category"] == "config_or_operational"
        assert len(d2["classification_history"]) == 2
        assert d2["classification_history"][0]["is_current"] is False
        assert d2["classification_history"][1]["is_current"] is True
        assert len(recorded_prs) == 0
    finally:
        app.dependency_overrides.clear()
