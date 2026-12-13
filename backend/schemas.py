"""Pydantic schemas for intake, classification, LLM validation, and API responses."""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


CaseCategory = Literal[
    "bug",
    "feature",
    "enhancement",
    "config_or_operational",
    "duplicate",
]

CaseStatus = Literal[
    "open",
    "needs_info",
    "classified",
    "resolved",
    "prd_draft",
    "approved",
    "in_progress",
    "ready_for_confirmation",
    "confirmed",
    "reopened",
    "needs_human",
]


class ExtractedFact(BaseModel):
    """A single structured fact or unknown item extracted from a user message."""

    key: str = Field(..., min_length=1, max_length=64)
    value: str = Field(..., min_length=1, max_length=300)

    @field_validator("key")
    @classmethod
    def normalize_key(cls, v: str) -> str:
        return v.strip().lower().replace(" ", "_")


class IntakeExtractionOutput(BaseModel):
    """Validated LLM output for Step 1 of an intake turn."""

    case_title: Optional[str] = Field(default=None, max_length=120)
    new_facts: list[ExtractedFact] = Field(default_factory=list)
    unknown_items: list[ExtractedFact] = Field(default_factory=list)
    missing_info: list[str] = Field(default_factory=list)
    vague_or_solution_flags: list[str] = Field(default_factory=list)
    doc_search_query: Optional[str] = Field(default=None, max_length=120)
    similar_case_query: Optional[str] = Field(default=None, max_length=120)


class DuplicateCheckOutput(BaseModel):
    """Validated LLM output for dedicated pre-classification duplicate check."""

    is_duplicate: bool
    matched_case_id: Optional[str] = None
    reason: str = Field(..., min_length=5, max_length=400)


class DuplicateCheckRecord(BaseModel):
    """Result of comparing a complaint against candidate similar cases."""

    is_duplicate: bool
    matched_case_id: Optional[str] = None
    reason: str


class ClassificationDecisionOutput(BaseModel):
    """Validated LLM output for classification and contextual follow-up."""

    category: CaseCategory
    confidence: float = Field(..., ge=0.0, le=1.0)
    evidence: list[str] = Field(..., min_length=1, max_length=5)
    what_would_change: str = Field(..., min_length=5, max_length=400)
    reasoning: str = Field(..., min_length=5, max_length=500)
    duplicate_of_case_id: Optional[str] = None
    enough_information: bool
    questions: list[str] = Field(default_factory=list)
    assistant_message: str = Field(..., min_length=1, max_length=900)

    @field_validator("questions")
    @classmethod
    def enforce_max_two_questions(cls, v: list[str]) -> list[str]:
        cleaned = [q.strip() for q in v if q and q.strip()]
        if len(cleaned) > 2:
            raise ValueError("At most 2 questions may be asked per turn.")
        return cleaned


class CreateCaseRequest(BaseModel):
    """Request body for POST /cases."""

    message: str = Field(..., min_length=1, max_length=4000)
    title: Optional[str] = Field(default=None, max_length=120)
    demo_wrong_first_patch: bool = Field(default=False)

    @field_validator("message")
    @classmethod
    def strip_message(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("message must not be blank")
        return cleaned


class AddMessageRequest(BaseModel):
    """Request body for POST /cases/{id}/messages."""

    message: str = Field(..., min_length=1, max_length=4000)
    demo_wrong_first_patch: bool = Field(default=False)

    @field_validator("message")
    @classmethod
    def strip_message(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("message must not be blank")
        return cleaned


class InvestigationReadCodeCall(BaseModel):
    path: str = Field(..., min_length=1, max_length=150)
    start_line: int = Field(default=1, ge=1)
    end_line: int = Field(default=120, ge=1)


class InvestigationPlanOutput(BaseModel):
    """LLM output selecting bounded read-only sandbox investigation actions."""

    doc_paths: list[str] = Field(default_factory=list, max_length=3)
    code_reads: list[InvestigationReadCodeCall] = Field(default_factory=list, max_length=3)
    sql_queries: list[str] = Field(default_factory=list, max_length=3)
    log_queries: list[str] = Field(default_factory=list, max_length=2)


class EvidenceCitation(BaseModel):
    source: str = Field(..., min_length=1, max_length=150)
    detail: str = Field(..., min_length=1, max_length=400)


class InvestigationVerdictOutput(BaseModel):
    """Validated LLM output summarizing expected vs actual behavior and root cause."""

    verdict: Literal[
        "confirmed_bug",
        "intentional_behavior",
        "not_reproducible",
        "cannot_verify",
    ]
    final_category: CaseCategory
    confidence: float = Field(..., ge=0.0, le=1.0)
    expected_behavior: str = Field(..., min_length=5, max_length=600)
    actual_behavior: str = Field(..., min_length=5, max_length=600)
    root_cause: str = Field(..., min_length=5, max_length=1200)
    cited_evidence: list[EvidenceCitation] = Field(..., min_length=1, max_length=8)
    hypothesis: Optional[str] = Field(default=None, max_length=500)


class ReproductionTestOutput(BaseModel):
    """Validated LLM output generating a standalone pytest reproduction test inside sandbox/tests/."""

    filename: str = Field(..., min_length=5, max_length=80)
    test_code: str = Field(..., min_length=20, max_length=6000)


class CodeEdit(BaseModel):
    """Exact search-and-replace edit targeting a sandbox source file."""

    file_path: str = Field(..., min_length=1, max_length=150)
    old_text: str = Field(..., min_length=1, max_length=3000)
    new_text: str = Field(..., max_length=3000)


class CodePatchOutput(BaseModel):
    """Validated LLM output proposing a targeted fix inside sandbox/."""

    hypothesis: str = Field(..., min_length=5, max_length=500)
    summary: str = Field(..., min_length=5, max_length=400)
    edits: list[CodeEdit] = Field(..., min_length=1, max_length=5)


class ResolutionRecord(BaseModel):
    id: int
    verdict: str
    expected_behavior: str
    actual_behavior: str
    root_cause: str
    cited_evidence: list[dict]
    hypotheses: list[str]
    patches: list[dict]
    repro_test_path: Optional[str] = None
    repro_test_output: Optional[str] = None
    verification_test_output: Optional[str] = None
    retry_count: int
    demo_wrong_first_patch: bool
    pr_branch: Optional[str] = None
    pr_number: Optional[int] = None
    pr_url: Optional[str] = None
    created_at: datetime


class MessageRecord(BaseModel):
    id: int
    role: str
    content: str
    turn_number: int
    created_at: datetime


class FactRecord(BaseModel):
    fact_key: str
    fact_value: str
    status: Literal["known", "unknown"]
    source_turn: int
    updated_at: datetime


class ClassificationRecord(BaseModel):
    id: int
    category: CaseCategory
    confidence: float
    evidence: list[str]
    what_would_change: str
    reasoning: str
    duplicate_of_case_id: Optional[str] = None
    model_used: str
    turn_number: int
    is_current: bool
    created_at: datetime


class AuditRecord(BaseModel):
    id: int
    event_type: str
    actor: str
    model_used: Optional[str] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    latency_ms: Optional[float] = None
    details: dict
    created_at: datetime


class PRDRequirement(BaseModel):
    id: str = Field(..., min_length=2, max_length=24)
    text: str = Field(..., min_length=3, max_length=400)
    source: str = Field(..., min_length=2, max_length=150)
    priority: Literal["must", "should", "could"] = "must"
    status: Literal["agreed", "proposed"] = "proposed"


class PRDAlternative(BaseModel):
    option: str = Field(..., min_length=2, max_length=250)
    pros: str = Field(..., min_length=2, max_length=250)
    cons: str = Field(..., min_length=2, max_length=250)


class PRDDocument(BaseModel):
    problem: str = Field(default="TBD", max_length=500)
    users: str = Field(default="TBD", max_length=300)
    current_process: str = Field(default="TBD", max_length=400)
    baseline: str = Field(default="TBD", max_length=300)
    scope: list[str] = Field(default_factory=lambda: ["TBD"])
    out_of_scope: list[str] = Field(default_factory=list)
    requirements: list[PRDRequirement] = Field(default_factory=list)
    edge_cases: list[str] = Field(default_factory=lambda: ["TBD"])
    open_questions: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=lambda: ["TBD"])
    metrics: list[str] = Field(default_factory=lambda: ["TBD"])


class PRDDraftLLMOutput(BaseModel):
    """Validated LLM output for PRD discovery and versioned drafting."""

    discovery_questions: list[str] = Field(default_factory=list, max_length=4)
    existing_capabilities: list[str] = Field(default_factory=list, max_length=6)
    alternatives: list[PRDAlternative] = Field(default_factory=list, max_length=4)
    prd: PRDDocument


class ConflictOption(BaseModel):
    option: str = Field(..., min_length=2, max_length=250)
    impact: str = Field(..., min_length=2, max_length=250)


class ConflictDetectionLLMOutput(BaseModel):
    """Validated LLM output checking if stakeholder feedback contradicts existing positions."""

    has_conflict: bool
    topic: str = Field(..., min_length=2, max_length=160)
    existing_author_name: Optional[str] = Field(default=None, max_length=120)
    existing_position_text: Optional[str] = Field(default=None, max_length=400)
    proposed_options: list[ConflictOption] = Field(default_factory=list, max_length=4)


class PRDDiscoverRequest(BaseModel):
    additional_context: Optional[str] = Field(default=None, max_length=2000)


class StakeholderFeedbackRequest(BaseModel):
    statement: str = Field(..., min_length=3, max_length=2000)
    topic: Optional[str] = Field(default=None, max_length=120)


class ConflictResolveRequest(BaseModel):
    chosen_option: str = Field(..., min_length=2, max_length=250)
    decision: str = Field(..., min_length=3, max_length=500)
    reason: str = Field(..., min_length=3, max_length=500)


class PRDApproveRequest(BaseModel):
    version: int = Field(..., ge=1)
    notes: Optional[str] = Field(default=None, max_length=400)


class TicketUpdateRequest(BaseModel):
    status: Optional[Literal["todo", "in_progress", "blocked", "done"]] = None
    blocker_reason: Optional[str] = Field(default=None, max_length=400)
    assigned_to: Optional[str] = Field(default=None, max_length=80)


class ConfirmCaseRequest(BaseModel):
    notes: Optional[str] = Field(default=None, max_length=500)


class ReopenCaseRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=600)


class PRDVersionRecord(BaseModel):
    id: int
    case_id: str
    version_number: int
    status: str
    content: dict
    diff_from_previous: dict
    discovery_questions: list[str]
    existing_capabilities: list[str]
    alternatives: list[dict]
    created_by: Optional[str] = None
    model_used: Optional[str] = None
    created_at: datetime


class PRDConflictRecord(BaseModel):
    id: int
    case_id: str
    prd_version_id: Optional[int] = None
    topic: str
    position_a_author_id: Optional[str] = None
    position_a_author_name: str
    position_a_text: str
    position_b_author_id: Optional[str] = None
    position_b_author_name: str
    position_b_text: str
    proposed_options: list[dict]
    status: str
    chosen_option: Optional[str] = None
    decision: Optional[str] = None
    decision_reason: Optional[str] = None
    decided_by: Optional[str] = None
    created_at: datetime
    resolved_at: Optional[datetime] = None


class PRDApprovalRecord(BaseModel):
    id: int
    case_id: str
    prd_version_id: int
    version_number: int
    approved_by: str
    notes: Optional[str] = None
    created_at: datetime


class TicketRecord(BaseModel):
    id: str
    case_id: str
    prd_version_id: int
    title: str
    description: str
    requirement_ids: list[str]
    status: str
    blocker_reason: Optional[str] = None
    assigned_to: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class NotificationRecord(BaseModel):
    id: int
    recipient_id: str
    case_id: str
    notification_type: str
    message: str
    read: bool
    created_at: datetime


class CaseResponse(BaseModel):
    """API response for POST /cases, POST /cases/{id}/messages, and GET /cases/{id}."""

    case_id: str
    thread_id: str
    owner_id: Optional[str] = None
    title: str
    status: CaseStatus
    turn_count: int
    assistant_message: Optional[str] = None
    questions: list[str] = Field(default_factory=list)
    missing_info: list[str] = Field(default_factory=list)
    known_facts: list[FactRecord] = Field(default_factory=list)
    unknown_items: list[FactRecord] = Field(default_factory=list)
    current_classification: Optional[ClassificationRecord] = None
    duplicate_check: Optional[DuplicateCheckRecord] = None
    resolution: Optional[ResolutionRecord] = None
    prd_versions: list[PRDVersionRecord] = Field(default_factory=list)
    conflicts: list[PRDConflictRecord] = Field(default_factory=list)
    approvals: list[PRDApprovalRecord] = Field(default_factory=list)
    tickets: list[TicketRecord] = Field(default_factory=list)
    classification_history: list[ClassificationRecord] = Field(default_factory=list)
    messages: list[MessageRecord] = Field(default_factory=list)
    audit_log: list[AuditRecord] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
