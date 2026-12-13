"""FastAPI entry point for the CloseLoop backend."""

from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException

from backend.config import settings
from backend.db import PostgresStore
from backend.github_client import GitHubClient
from backend.graph import IntakeWorkflowService, MAX_TURNS
from backend.llm import GroqClient
from backend.resolver import ResolutionService
from backend.schemas import (
    AddMessageRequest,
    AuditRecord,
    CaseResponse,
    ClassificationRecord,
    CreateCaseRequest,
    DuplicateCheckRecord,
    FactRecord,
    MessageRecord,
    ResolutionRecord,
)


_store: Optional[PostgresStore] = None
_llm_client: Optional[GroqClient] = None
_github_client: Optional[GitHubClient] = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialize Postgres schema/pool, Groq client, and GitHub client on startup."""
    global _store, _llm_client, _github_client
    if settings.database_url:
        _store = PostgresStore(settings.database_url)
        _store.open()
    _llm_client = GroqClient()
    _github_client = GitHubClient()
    try:
        yield
    finally:
        if _github_client is not None:
            _github_client.close()
            _github_client = None
        if _llm_client is not None:
            _llm_client.close()
            _llm_client = None
        if _store is not None:
            _store.close()
            _store = None


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="CloseLoop backend API.",
    lifespan=lifespan,
)


def get_store() -> PostgresStore:
    """Return the configured PostgresStore."""
    global _store
    if _store is None:
        if not settings.database_url:
            raise HTTPException(status_code=503, detail="DATABASE_URL is not configured")
        _store = PostgresStore(settings.database_url)
        _store.open()
    return _store


def get_llm_client() -> GroqClient:
    """Return the configured GroqClient."""
    global _llm_client
    if _llm_client is None:
        _llm_client = GroqClient()
    return _llm_client


def get_github_client() -> GitHubClient:
    """Return the configured GitHubClient."""
    global _github_client
    if _github_client is None:
        _github_client = GitHubClient()
    return _github_client


def get_workflow_service(
    store: PostgresStore = Depends(get_store),
    llm: GroqClient = Depends(get_llm_client),
) -> IntakeWorkflowService:
    """Build IntakeWorkflowService for request handling."""
    return IntakeWorkflowService(store=store, llm=llm)


def get_resolution_service(
    store: PostgresStore = Depends(get_store),
    llm: GroqClient = Depends(get_llm_client),
    github: GitHubClient = Depends(get_github_client),
) -> ResolutionService:
    """Build ResolutionService for Step 3 bug investigation and PR creation."""
    return ResolutionService(store=store, llm=llm, github_client=github)


def _derive_initial_title(message: str, explicit_title: Optional[str]) -> str:
    if explicit_title and explicit_title.strip():
        return explicit_title.strip()[:120]
    first_line = message.strip().splitlines()[0]
    return first_line[:90]


def _should_run_investigation(state: dict[str, Any]) -> bool:
    if state.get("llm_failed"):
        return False
    cls = state.get("classification") or {}
    category = cls.get("category")
    return state.get("status") == "classified" and category in ("bug", "config_or_operational")


def _build_case_response(
    store: PostgresStore,
    case_id: str,
    *,
    checkpoint_state: Optional[dict[str, Any]] = None,
    workflow: Optional[IntakeWorkflowService] = None,
) -> CaseResponse:
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")

    messages = store.get_messages(case_id)
    facts = store.get_facts(case_id)
    classifications = store.get_classifications(case_id)
    resolutions = store.get_resolutions(case_id)
    audit_log = store.get_audit_log(case_id)

    state = checkpoint_state
    if state is None and workflow is not None:
        try:
            state = workflow.get_checkpoint_state(case["thread_id"])
        except Exception:
            state = {}
    state = state or {}

    known_facts = [FactRecord(**f) for f in facts if f["status"] == "known"]
    unknown_items = [FactRecord(**f) for f in facts if f["status"] == "unknown"]

    cls_records = [ClassificationRecord(**c) for c in classifications]
    current_cls = next((c for c in reversed(cls_records) if c.is_current), None)
    latest_res = ResolutionRecord(**resolutions[-1]) if resolutions else None

    assistant_msgs = [m for m in messages if m["role"] == "assistant"]
    latest_assistant = (
        assistant_msgs[-1]["content"]
        if assistant_msgs
        else state.get("assistant_message")
    )

    dup_raw = state.get("duplicate_check")
    dup_record = DuplicateCheckRecord(**dup_raw) if isinstance(dup_raw, dict) else None

    return CaseResponse(
        case_id=case["id"],
        thread_id=case["thread_id"],
        title=case["title"],
        status=case["status"],
        turn_count=case["turn_count"],
        assistant_message=latest_assistant,
        questions=list(state.get("questions") or []),
        missing_info=list(state.get("missing_info") or []),
        known_facts=known_facts,
        unknown_items=unknown_items,
        current_classification=current_cls,
        duplicate_check=dup_record,
        resolution=latest_res,
        classification_history=cls_records,
        messages=[MessageRecord(**m) for m in messages],
        audit_log=[AuditRecord(**a) for a in audit_log],
        created_at=case["created_at"],
        updated_at=case["updated_at"],
    )


@app.get("/health")
def health() -> dict[str, str]:
    """Return service health status."""
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
    }


@app.post("/cases", response_model=CaseResponse, status_code=201)
def create_case(
    payload: CreateCaseRequest,
    store: PostgresStore = Depends(get_store),
    workflow: IntakeWorkflowService = Depends(get_workflow_service),
    resolver: ResolutionService = Depends(get_resolution_service),
) -> CaseResponse:
    """Create a new complaint case, run intake/classification, and investigate when warranted."""
    title = _derive_initial_title(payload.message, payload.title)
    case = store.create_case(title=title, initial_message=payload.message)
    store.record_audit_event(
        case["id"],
        event_type="case_created",
        actor="user",
        details={"title": title, "demo_wrong_first_patch": payload.demo_wrong_first_patch},
    )
    final_state = workflow.run_turn(case["id"], payload.message, title=title)
    if _should_run_investigation(final_state):
        resolver.investigate_and_resolve(
            case["id"],
            demo_wrong_first_patch=payload.demo_wrong_first_patch,
        )
    return _build_case_response(store, case["id"], checkpoint_state=final_state)


@app.post("/cases/{case_id}/messages", response_model=CaseResponse)
def add_case_message(
    case_id: str,
    payload: AddMessageRequest,
    store: PostgresStore = Depends(get_store),
    workflow: IntakeWorkflowService = Depends(get_workflow_service),
    resolver: ResolutionService = Depends(get_resolution_service),
) -> CaseResponse:
    """Append a user follow-up message, trigger reclassification, and investigate when warranted."""
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    if case["turn_count"] >= MAX_TURNS:
        raise HTTPException(
            status_code=409,
            detail=f"Case {case_id} has reached the maximum limit of {MAX_TURNS} turns.",
        )

    final_state = workflow.run_turn(case_id, payload.message)
    if _should_run_investigation(final_state):
        resolver.investigate_and_resolve(
            case_id,
            demo_wrong_first_patch=payload.demo_wrong_first_patch,
        )
    return _build_case_response(store, case_id, checkpoint_state=final_state)


@app.get("/cases/{case_id}", response_model=CaseResponse)
def get_case(
    case_id: str,
    store: PostgresStore = Depends(get_store),
    workflow: IntakeWorkflowService = Depends(get_workflow_service),
) -> CaseResponse:
    """Fetch a case, its facts, messages, classification history, resolution, and audit log."""
    return _build_case_response(store, case_id, workflow=workflow)
