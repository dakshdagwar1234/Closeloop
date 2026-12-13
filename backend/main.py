"""FastAPI entry point for the CloseLoop backend."""

from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from backend.auth import (
    AuthUser,
    LoginRequest,
    TokenResponse,
    assert_case_message_access,
    assert_case_view_access,
    authenticate_user,
    create_access_token,
    get_authenticated_user,
    require_roles,
    seed_demo_users,
)
from backend.config import DEV_JWT_FALLBACK, settings
from backend.db import PostgresStore
from backend.followup import ApprovalAndFollowupService
from backend.github_client import GitHubClient
from backend.graph import IntakeWorkflowService, MAX_TURNS
from backend.llm import GroqClient
from backend.prd import PRDService
from backend.ratelimit import enforce_llm_rate_limit
from backend.resolver import ResolutionService
from sandbox.config import load_config as load_sandbox_config
from sandbox.seed import seed_database as seed_sandbox_database
from backend.schemas import (
    AddMessageRequest,
    AuditRecord,
    CaseResponse,
    ClassificationRecord,
    ConfirmCaseRequest,
    ConflictResolveRequest,
    CreateCaseRequest,
    DuplicateCheckRecord,
    FactRecord,
    MessageRecord,
    NotificationRecord,
    PRDApprovalRecord,
    PRDApproveRequest,
    PRDConflictRecord,
    PRDDiscoverRequest,
    PRDVersionRecord,
    ReopenCaseRequest,
    ResolutionRecord,
    StakeholderFeedbackRequest,
    TicketRecord,
    TicketUpdateRequest,
)


_store: Optional[PostgresStore] = None
_llm_client: Optional[GroqClient] = None
_github_client: Optional[GitHubClient] = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialize Postgres schema/pool, demo users, sandbox DB, Groq client, and GitHub client on startup."""
    global _store, _llm_client, _github_client
    if settings.environment.lower() == "production":
        if settings.jwt_secret == DEV_JWT_FALLBACK or len(settings.jwt_secret) < 32:
            raise RuntimeError("Production requires a strong JWT_SECRET (>= 32 characters).")

    sb_cfg = load_sandbox_config()
    if not sb_cfg.db_path.is_file():
        seed_sandbox_database(db_path=sb_cfg.db_path, log_file_path=sb_cfg.log_file_path)

    if settings.database_url:
        _store = PostgresStore(settings.database_url)
        _store.open()
        seed_demo_users(_store)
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

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list(),
    allow_origin_regex=settings.cors_origin_regex or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_store() -> PostgresStore:
    """Return the configured PostgresStore with seeded demo users."""
    global _store
    if _store is None:
        if not settings.database_url:
            raise HTTPException(status_code=503, detail="DATABASE_URL is not configured")
        _store = PostgresStore(settings.database_url)
        _store.open()
        seed_demo_users(_store)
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
    return IntakeWorkflowService(store=store, llm=llm)


def get_resolution_service(
    store: PostgresStore = Depends(get_store),
    llm: GroqClient = Depends(get_llm_client),
    github: GitHubClient = Depends(get_github_client),
) -> ResolutionService:
    return ResolutionService(store=store, llm=llm, github_client=github)


def get_prd_service(
    store: PostgresStore = Depends(get_store),
    llm: GroqClient = Depends(get_llm_client),
) -> PRDService:
    return PRDService(store=store, llm=llm)


def get_followup_service(
    store: PostgresStore = Depends(get_store),
) -> ApprovalAndFollowupService:
    return ApprovalAndFollowupService(store=store)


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
    prd_versions = store.get_prd_versions(case_id)
    conflicts = store.get_conflicts(case_id)
    approvals = store.get_approvals(case_id)
    tickets = store.get_tickets_for_case(case_id)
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
        owner_id=case.get("owner_id"),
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
        prd_versions=[PRDVersionRecord(**p) for p in prd_versions],
        conflicts=[PRDConflictRecord(**c) for c in conflicts],
        approvals=[PRDApprovalRecord(**a) for a in approvals],
        tickets=[TicketRecord(**t) for t in tickets],
        classification_history=cls_records,
        messages=[MessageRecord(**m) for m in messages],
        audit_log=[AuditRecord(**a) for a in audit_log],
        created_at=case["created_at"],
        updated_at=case["updated_at"],
    )


@app.get("/health")
def health() -> dict[str, str]:
    """Return service and database connectivity health status."""
    db_status = "unconfigured"
    if settings.database_url:
        try:
            store = get_store()
            with store.connection() as conn:
                conn.execute("SELECT 1")
            db_status = "connected"
        except Exception:
            db_status = "error"
    return {
        "status": "ok" if db_status != "error" else "degraded",
        "service": settings.app_name,
        "version": settings.app_version,
        "database": db_status,
    }


@app.post("/auth/login", response_model=TokenResponse)
def login(
    payload: LoginRequest,
    store: PostgresStore = Depends(get_store),
) -> TokenResponse:
    """Authenticate a seeded user and return a signed JWT; role comes strictly from DB."""
    seed_demo_users(store)
    user = authenticate_user(store, payload.username, payload.password)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    token = create_access_token(user)
    return TokenResponse(access_token=token, user=user)


@app.get("/auth/me", response_model=AuthUser)
def auth_me(user: AuthUser = Depends(get_authenticated_user)) -> AuthUser:
    """Return the authenticated user's profile and role."""
    return user


@app.get("/cases")
def list_cases(
    user: AuthUser = Depends(get_authenticated_user),
    store: PostgresStore = Depends(get_store),
) -> list[dict[str, Any]]:
    """List cases visible to the current user (requesters see only their own cases)."""
    owner_filter = user.id if user.role == "requester" else None
    return store.list_cases(owner_id=owner_filter)


@app.post("/cases", response_model=CaseResponse, status_code=201)
def create_case(
    payload: CreateCaseRequest,
    user: AuthUser = Depends(enforce_llm_rate_limit),
    store: PostgresStore = Depends(get_store),
    workflow: IntakeWorkflowService = Depends(get_workflow_service),
    resolver: ResolutionService = Depends(get_resolution_service),
) -> CaseResponse:
    """Create a new complaint case owned by the authenticated user and run intake."""
    title = _derive_initial_title(payload.message, payload.title)
    case = store.create_case(title=title, initial_message=payload.message, owner_id=user.id)
    store.record_audit_event(
        case["id"],
        event_type="case_created",
        actor=user.username,
        details={
            "title": title,
            "owner_id": user.id,
            "role": user.role,
            "demo_wrong_first_patch": payload.demo_wrong_first_patch,
        },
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
    user: AuthUser = Depends(enforce_llm_rate_limit),
    store: PostgresStore = Depends(get_store),
    workflow: IntakeWorkflowService = Depends(get_workflow_service),
    resolver: ResolutionService = Depends(get_resolution_service),
) -> CaseResponse:
    """Append a user follow-up message, trigger reclassification, and investigate when warranted."""
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    assert_case_message_access(case, user)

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
    user: AuthUser = Depends(get_authenticated_user),
    store: PostgresStore = Depends(get_store),
    workflow: IntakeWorkflowService = Depends(get_workflow_service),
) -> CaseResponse:
    """Fetch a case, enforcing ownership for requesters."""
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    assert_case_view_access(case, user)
    return _build_case_response(store, case_id, workflow=workflow)


@app.post("/cases/{case_id}/prd", response_model=PRDVersionRecord)
def discover_or_update_prd(
    case_id: str,
    payload: PRDDiscoverRequest = PRDDiscoverRequest(),
    user: AuthUser = Depends(enforce_llm_rate_limit),
    store: PostgresStore = Depends(get_store),
    prd_service: PRDService = Depends(get_prd_service),
) -> PRDVersionRecord:
    """Run PRD discovery/drafting or create a new PRD version with diff."""
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    assert_case_view_access(case, user)
    row = prd_service.discover_or_update_prd(
        case_id,
        user,
        additional_context=payload.additional_context,
    )
    return PRDVersionRecord(**row)


@app.get("/cases/{case_id}/prd")
def get_case_prd(
    case_id: str,
    user: AuthUser = Depends(get_authenticated_user),
    store: PostgresStore = Depends(get_store),
) -> dict[str, Any]:
    """Fetch all PRD versions, conflicts, and approvals for a case."""
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    assert_case_view_access(case, user)
    return {
        "case_id": case_id,
        "versions": [PRDVersionRecord(**p) for p in store.get_prd_versions(case_id)],
        "conflicts": [PRDConflictRecord(**c) for c in store.get_conflicts(case_id)],
        "approvals": [PRDApprovalRecord(**a) for a in store.get_approvals(case_id)],
    }


@app.post("/cases/{case_id}/prd/feedback")
def submit_stakeholder_feedback(
    case_id: str,
    payload: StakeholderFeedbackRequest,
    user: AuthUser = Depends(require_roles("stakeholder", "admin")),
    _rate_limit: AuthUser = Depends(enforce_llm_rate_limit),
    prd_service: PRDService = Depends(get_prd_service),
) -> dict[str, Any]:
    """Submit stakeholder input; records conflicts without overwriting when contradictions arise."""
    res = prd_service.submit_stakeholder_feedback(
        case_id,
        user,
        statement=payload.statement,
        topic=payload.topic,
    )
    return {
        "conflict_detected": res["conflict_detected"],
        "conflict": PRDConflictRecord(**res["conflict"]) if res["conflict"] else None,
        "prd_version": PRDVersionRecord(**res["prd_version"]),
    }


@app.post("/cases/{case_id}/prd/conflicts/{conflict_id}/resolve")
def resolve_prd_conflict(
    case_id: str,
    conflict_id: int,
    payload: ConflictResolveRequest,
    user: AuthUser = Depends(require_roles("stakeholder", "admin")),
    _rate_limit: AuthUser = Depends(enforce_llm_rate_limit),
    prd_service: PRDService = Depends(get_prd_service),
) -> dict[str, Any]:
    """Resolve an open stakeholder conflict with an explicit decision and reason."""
    res = prd_service.resolve_conflict(
        case_id,
        conflict_id,
        user,
        chosen_option=payload.chosen_option,
        decision=payload.decision,
        reason=payload.reason,
    )
    return {
        "conflict": PRDConflictRecord(**res["conflict"]),
        "prd_version": PRDVersionRecord(**res["prd_version"]),
    }


@app.post("/cases/{case_id}/prd/approve")
def approve_prd(
    case_id: str,
    payload: PRDApproveRequest,
    user: AuthUser = Depends(require_roles("stakeholder")),
    followup: ApprovalAndFollowupService = Depends(get_followup_service),
) -> dict[str, Any]:
    """Approve a specific PRD version (stakeholder only) and idempotently create linked tickets."""
    res = followup.approve_prd(
        case_id,
        user,
        version_number=payload.version,
        notes=payload.notes,
    )
    return {
        "approval": PRDApprovalRecord(**res["approval"]),
        "tickets": [TicketRecord(**t) for t in res["tickets"]],
        "idempotent_replay": res["idempotent_replay"],
    }


@app.get("/cases/{case_id}/tickets", response_model=list[TicketRecord])
def list_case_tickets(
    case_id: str,
    user: AuthUser = Depends(get_authenticated_user),
    store: PostgresStore = Depends(get_store),
) -> list[TicketRecord]:
    """Return implementation tickets for a case (enforcing requester ownership)."""
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    assert_case_view_access(case, user)
    return [TicketRecord(**t) for t in store.get_tickets_for_case(case_id)]


@app.patch("/tickets/{ticket_id}", response_model=TicketRecord)
def update_ticket(
    ticket_id: str,
    payload: TicketUpdateRequest,
    user: AuthUser = Depends(require_roles("engineer", "admin")),
    followup: ApprovalAndFollowupService = Depends(get_followup_service),
) -> TicketRecord:
    """Update ticket status or blocker details (engineer or admin only)."""
    row = followup.update_ticket(
        ticket_id,
        user,
        status=payload.status,
        blocker_reason=payload.blocker_reason,
        assigned_to=payload.assigned_to,
    )
    return TicketRecord(**row)


@app.post("/follow-ups/run")
def run_followups(
    user: AuthUser = Depends(require_roles("engineer", "admin")),
    followup: ApprovalAndFollowupService = Depends(get_followup_service),
) -> dict[str, Any]:
    """Scan active cases and emit reminders for pending approvals, missing info, and blockers."""
    res = followup.run_followups(user)
    return {
        "cases_scanned": res["cases_scanned"],
        "notifications_created": res["notifications_created"],
        "notifications": [NotificationRecord(**n) for n in res["notifications"]],
    }


@app.get("/notifications", response_model=list[NotificationRecord])
def list_notifications(
    all_users: bool = False,
    user: AuthUser = Depends(get_authenticated_user),
    store: PostgresStore = Depends(get_store),
) -> list[NotificationRecord]:
    """List notifications for the authenticated user (admins may pass ?all_users=true)."""
    if all_users and user.role != "admin":
        raise HTTPException(status_code=403, detail="Only admins can view all users' notifications.")
    recipient = None if (all_users and user.role == "admin") else user.id
    return [NotificationRecord(**n) for n in store.get_notifications(recipient)]


@app.post("/cases/{case_id}/confirm", response_model=CaseResponse)
def confirm_case(
    case_id: str,
    payload: ConfirmCaseRequest = ConfirmCaseRequest(),
    user: AuthUser = Depends(get_authenticated_user),
    store: PostgresStore = Depends(get_store),
    followup: ApprovalAndFollowupService = Depends(get_followup_service),
    workflow: IntakeWorkflowService = Depends(get_workflow_service),
) -> CaseResponse:
    """Allow the owning requester to confirm resolution (used for both PRD and bug cases)."""
    followup.confirm_case(case_id, user, notes=payload.notes)
    return _build_case_response(store, case_id, workflow=workflow)


@app.post("/cases/{case_id}/reopen", response_model=CaseResponse)
def reopen_case(
    case_id: str,
    payload: ReopenCaseRequest,
    user: AuthUser = Depends(get_authenticated_user),
    store: PostgresStore = Depends(get_store),
    followup: ApprovalAndFollowupService = Depends(get_followup_service),
    workflow: IntakeWorkflowService = Depends(get_workflow_service),
) -> CaseResponse:
    """Allow the owning requester to reopen a case with a reason (used for both PRD and bug cases)."""
    followup.reopen_case(case_id, user, reason=payload.reason)
    return _build_case_response(store, case_id, workflow=workflow)
