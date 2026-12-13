"""LangGraph intake and classification workflow backed by PostgresSaver."""

from typing import Any, Optional, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from backend.db import PostgresStore
from backend.llm import LLMCallAttempt, LLMCallFailedError, LLMResult
from backend.prompts import (
    build_classification_messages,
    build_duplicate_check_messages,
    build_extraction_messages,
)
from backend.schemas import (
    ClassificationDecisionOutput,
    DuplicateCheckOutput,
    IntakeExtractionOutput,
)
from backend.tools import find_similar_cases, search_docs


CONFIDENCE_THRESHOLD = 0.75
MAX_TURNS = 5


class StructuredLLM(Protocol):
    """Protocol implemented by GroqClient and unit-test fake LLMs."""

    def structured_call(
        self,
        *,
        messages: list[dict[str, str]],
        response_model: Any,
        max_completion_tokens: int = 1100,
    ) -> LLMResult: ...


class IntakeGraphState(TypedDict, total=False):
    case_id: str
    turn_count: int
    latest_user_message: str
    case_title: str
    known_facts: list[dict[str, Any]]
    unknown_items: list[dict[str, Any]]
    missing_info: list[str]
    vague_or_solution_flags: list[str]
    doc_search_query: str
    similar_case_query: str
    doc_results: list[dict[str, Any]]
    similar_cases: list[dict[str, Any]]
    duplicate_check: Optional[dict[str, Any]]
    prior_questions: list[str]
    questions: list[str]
    assistant_message: str
    classification: Optional[dict[str, Any]]
    status: str
    llm_failed: bool
    failure_reason: Optional[str]


def _log_llm_attempts(
    store: PostgresStore,
    case_id: str,
    actor: str,
    attempts: list[LLMCallAttempt],
) -> None:
    for attempt in attempts:
        event_type = "llm_call"
        if attempt.phase in ("repair", "fallback_repair"):
            event_type = "llm_repair"
        elif attempt.phase == "fallback":
            event_type = "llm_fallback"

        store.record_audit_event(
            case_id,
            event_type=event_type,
            actor=actor,
            model_used=attempt.model_used,
            prompt_tokens=attempt.prompt_tokens,
            completion_tokens=attempt.completion_tokens,
            total_tokens=attempt.total_tokens,
            latency_ms=attempt.latency_ms,
            details={
                "phase": attempt.phase,
                "success": attempt.success,
                "status_code": attempt.status_code,
                "error": attempt.error,
            },
        )


def _normalize_question(text: str) -> str:
    return " ".join(text.lower().strip().rstrip("?").split())


def _filter_questions(
    questions: list[str],
    *,
    prior_questions: list[str],
    unknown_keys: list[str],
    turn_count: int,
) -> list[str]:
    if turn_count >= MAX_TURNS:
        return []
    prior_norm = {_normalize_question(q) for q in prior_questions}
    unknown_tokens = [k.replace("_", " ") for k in unknown_keys]

    filtered: list[str] = []
    seen: set[str] = set()
    for q in questions:
        norm = _normalize_question(q)
        if not norm or norm in prior_norm or norm in seen:
            continue
        if any(tok and tok in norm for tok in unknown_tokens):
            continue
        seen.add(norm)
        filtered.append(q.strip())
        if len(filtered) >= 2:
            break
    return filtered


class IntakeWorkflowService:
    """Runs the LangGraph intake & classification workflow with Postgres persistence."""

    def __init__(self, store: PostgresStore, llm: StructuredLLM) -> None:
        self.store = store
        self.llm = llm

    def _build_graph(self, checkpointer: Any):
        builder = StateGraph(IntakeGraphState)
        builder.add_node("intake_extract", self._node_intake_extract)
        builder.add_node("investigate", self._node_investigate)
        builder.add_node("duplicate_check", self._node_duplicate_check)
        builder.add_node("classify_and_respond", self._node_classify_and_respond)

        builder.add_edge(START, "intake_extract")
        builder.add_conditional_edges(
            "intake_extract",
            lambda s: "end" if s.get("llm_failed") else "investigate",
            {"investigate": "investigate", "end": END},
        )
        builder.add_edge("investigate", "duplicate_check")
        builder.add_conditional_edges(
            "duplicate_check",
            lambda s: "end" if s.get("llm_failed") else "classify_and_respond",
            {"classify_and_respond": "classify_and_respond", "end": END},
        )
        builder.add_edge("classify_and_respond", END)
        return builder.compile(checkpointer=checkpointer)

    def _node_intake_extract(self, state: IntakeGraphState) -> dict[str, Any]:
        case_id = state["case_id"]
        turn_count = state["turn_count"]
        messages = self.store.get_messages(case_id)
        all_facts = self.store.get_facts(case_id)
        known_facts = [f for f in all_facts if f["status"] == "known"]
        unknown_items = [f for f in all_facts if f["status"] == "unknown"]

        prompt_msgs = build_extraction_messages(
            messages=messages,
            known_facts=known_facts,
            unknown_items=unknown_items,
            turn_count=turn_count,
        )

        try:
            result = self.llm.structured_call(
                messages=prompt_msgs,
                response_model=IntakeExtractionOutput,
                max_completion_tokens=700,
            )
        except LLMCallFailedError as exc:
            _log_llm_attempts(self.store, case_id, "intake_agent", exc.attempts)
            return self._handle_llm_failure(case_id, turn_count, str(exc))

        _log_llm_attempts(self.store, case_id, "intake_agent", result.attempts)
        extracted: IntakeExtractionOutput = result.data

        known_keys = {f["fact_key"] for f in known_facts}
        unknown_keys = {f["fact_key"] for f in unknown_items}

        to_upsert: list[tuple[str, str, str]] = []
        for item in extracted.new_facts:
            to_upsert.append((item.key, item.value, "known"))
            known_keys.add(item.key)
            unknown_keys.discard(item.key)
        for item in extracted.unknown_items:
            if item.key not in known_keys:
                to_upsert.append((item.key, item.value, "unknown"))
                unknown_keys.add(item.key)

        self.store.upsert_facts(case_id, to_upsert, source_turn=turn_count)

        # Keep missing_info free of items already known or explicitly declined.
        blocked_keys = known_keys | unknown_keys
        filtered_missing = [
            m
            for m in extracted.missing_info
            if m.strip() and m.strip().lower().replace(" ", "_") not in blocked_keys
        ]

        refreshed = self.store.get_facts(case_id)
        refreshed_known = [f for f in refreshed if f["status"] == "known"]
        refreshed_unknown = [f for f in refreshed if f["status"] == "unknown"]

        if extracted.case_title:
            self.store.update_case(case_id, title=extracted.case_title)

        facts_text = " ".join(f"{k} {v}" for k, v, _ in to_upsert)
        if facts_text:
            self.store.update_case(case_id, append_search_text=facts_text)

        return {
            "case_title": extracted.case_title or state.get("case_title", ""),
            "known_facts": refreshed_known,
            "unknown_items": refreshed_unknown,
            "missing_info": filtered_missing,
            "vague_or_solution_flags": extracted.vague_or_solution_flags,
            "doc_search_query": extracted.doc_search_query or state.get("latest_user_message", ""),
            "similar_case_query": extracted.similar_case_query
            or state.get("latest_user_message", ""),
            "llm_failed": False,
        }

    def _node_investigate(self, state: IntakeGraphState) -> dict[str, Any]:
        case_id = state["case_id"]
        doc_query = state.get("doc_search_query") or state.get("latest_user_message", "")
        sim_query = state.get("similar_case_query") or state.get("latest_user_message", "")

        doc_results = search_docs(doc_query, max_results=3, max_chars_per_result=420)
        # Fallback doc search with user's raw message if extracted query returned nothing.
        if not doc_results and state.get("latest_user_message"):
            doc_results = search_docs(
                state["latest_user_message"],
                max_results=3,
                max_chars_per_result=420,
            )

        similar_cases = find_similar_cases(
            self.store,
            sim_query,
            exclude_case_id=case_id,
            limit=3,
        )
        if not similar_cases and state.get("latest_user_message"):
            similar_cases = find_similar_cases(
                self.store,
                state["latest_user_message"],
                exclude_case_id=case_id,
                limit=3,
            )

        self.store.record_audit_event(
            case_id,
            event_type="tool_call",
            actor="tool",
            details={
                "tool": "search_docs",
                "query": doc_query[:120],
                "hits": len(doc_results),
                "paths": [d["path"] for d in doc_results],
            },
        )
        self.store.record_audit_event(
            case_id,
            event_type="tool_call",
            actor="tool",
            details={
                "tool": "find_similar_cases",
                "query": sim_query[:120],
                "hits": len(similar_cases),
                "case_ids": [c["case_id"] for c in similar_cases],
            },
        )

        return {
            "doc_results": doc_results,
            "similar_cases": similar_cases,
        }

    def _node_duplicate_check(self, state: IntakeGraphState) -> dict[str, Any]:
        case_id = state["case_id"]
        turn_count = state["turn_count"]
        similar_cases = state.get("similar_cases") or []

        if not similar_cases:
            dup_result = {
                "is_duplicate": False,
                "matched_case_id": None,
                "reason": "No similar existing cases found in Postgres full-text search.",
            }
            self.store.record_audit_event(
                case_id,
                event_type="duplicate_check",
                actor="duplicate_checker",
                details=dup_result,
            )
            return {"duplicate_check": dup_result, "llm_failed": False}

        messages = self.store.get_messages(case_id)
        known_facts = state.get("known_facts", [])
        prompt_msgs = build_duplicate_check_messages(
            messages=messages,
            known_facts=known_facts,
            similar_cases=similar_cases,
        )

        try:
            result = self.llm.structured_call(
                messages=prompt_msgs,
                response_model=DuplicateCheckOutput,
                max_completion_tokens=450,
            )
        except LLMCallFailedError as exc:
            _log_llm_attempts(self.store, case_id, "duplicate_checker", exc.attempts)
            return self._handle_llm_failure(case_id, turn_count, str(exc))

        _log_llm_attempts(self.store, case_id, "duplicate_checker", result.attempts)
        check: DuplicateCheckOutput = result.data
        valid_ids = {c["case_id"] for c in similar_cases}
        matched_id = check.matched_case_id if check.matched_case_id in valid_ids else None
        is_dup = bool(check.is_duplicate and matched_id is not None)

        dup_result = {
            "is_duplicate": is_dup,
            "matched_case_id": matched_id if is_dup else None,
            "reason": check.reason,
        }
        self.store.record_audit_event(
            case_id,
            event_type="duplicate_check",
            actor="duplicate_checker",
            model_used=result.model_used,
            details=dup_result,
        )
        return {"duplicate_check": dup_result, "llm_failed": False}

    def _node_classify_and_respond(self, state: IntakeGraphState) -> dict[str, Any]:
        case_id = state["case_id"]
        turn_count = state["turn_count"]
        messages = self.store.get_messages(case_id)
        known_facts = state.get("known_facts", [])
        unknown_items = state.get("unknown_items", [])
        missing_info = state.get("missing_info", [])
        vague_flags = state.get("vague_or_solution_flags", [])
        doc_results = state.get("doc_results", [])
        similar_cases = state.get("similar_cases", [])
        duplicate_check = state.get("duplicate_check")
        prior_questions = list(state.get("prior_questions") or [])

        prior_history = self.store.get_classifications(case_id)
        prior_cls = prior_history[-1] if prior_history else None

        prompt_msgs = build_classification_messages(
            messages=messages,
            known_facts=known_facts,
            unknown_items=unknown_items,
            missing_info=missing_info,
            vague_or_solution_flags=vague_flags,
            doc_results=doc_results,
            similar_cases=similar_cases,
            duplicate_check=duplicate_check,
            prior_questions=prior_questions,
            prior_classification=prior_cls,
            turn_count=turn_count,
        )

        try:
            result = self.llm.structured_call(
                messages=prompt_msgs,
                response_model=ClassificationDecisionOutput,
                max_completion_tokens=950,
            )
        except LLMCallFailedError as exc:
            _log_llm_attempts(self.store, case_id, "classifier_agent", exc.attempts)
            return self._handle_llm_failure(case_id, turn_count, str(exc))

        _log_llm_attempts(self.store, case_id, "classifier_agent", result.attempts)
        decision: ClassificationDecisionOutput = result.data

        dup_id = decision.duplicate_of_case_id or (
            duplicate_check.get("matched_case_id")
            if isinstance(duplicate_check, dict) and duplicate_check.get("is_duplicate")
            else None
        )
        if decision.category == "duplicate" and dup_id:
            valid_ids = {c["case_id"] for c in similar_cases}
            if dup_id not in valid_ids and self.store.get_case(dup_id) is None:
                dup_id = None
        else:
            dup_id = None

        cls_row = self.store.record_classification(
            case_id,
            category=decision.category,
            confidence=round(float(decision.confidence), 4),
            evidence=decision.evidence,
            what_would_change=decision.what_would_change,
            reasoning=decision.reasoning,
            duplicate_of_case_id=dup_id,
            model_used=result.model_used,
            turn_number=turn_count,
        )

        self.store.record_audit_event(
            case_id,
            event_type="classification_recorded",
            actor="classifier_agent",
            model_used=result.model_used,
            details={
                "classification_id": cls_row["id"],
                "category": decision.category,
                "confidence": decision.confidence,
                "turn_number": turn_count,
                "used_fallback": result.used_fallback,
            },
        )

        unknown_keys = [f["fact_key"] for f in unknown_items] + [
            f["fact_key"] for f in known_facts
        ]
        filtered_questions = _filter_questions(
            decision.questions,
            prior_questions=prior_questions,
            unknown_keys=unknown_keys,
            turn_count=turn_count,
        )

        if turn_count >= MAX_TURNS:
            filtered_questions = []
            if decision.confidence >= CONFIDENCE_THRESHOLD:
                next_status = "classified"
                assistant_msg = decision.assistant_message
            else:
                next_status = "needs_human"
                assistant_msg = (
                    "Reached the 5-turn intake limit without sufficient confidence; "
                    "escalating this case for human review."
                )
                self.store.record_audit_event(
                    case_id,
                    event_type="needs_human",
                    actor="system",
                    details={"reason": "max_turns_low_confidence", "confidence": decision.confidence},
                )
        elif decision.enough_information and decision.confidence >= CONFIDENCE_THRESHOLD and not filtered_questions:
            next_status = "classified"
            assistant_msg = decision.assistant_message
        elif filtered_questions:
            next_status = "needs_info"
            assistant_msg = decision.assistant_message
        elif decision.confidence >= CONFIDENCE_THRESHOLD:
            next_status = "classified"
            assistant_msg = decision.assistant_message
        else:
            next_status = "needs_human"
            assistant_msg = (
                "Insufficient verifiable information to classify reliably; "
                "escalating this case for human review."
            )
            self.store.record_audit_event(
                case_id,
                event_type="needs_human",
                actor="system",
                details={"reason": "no_remaining_questions_low_confidence", "confidence": decision.confidence},
            )

        self.store.add_message(case_id, "assistant", assistant_msg, turn_count)
        self.store.update_case(
            case_id,
            status=next_status,
            turn_count=turn_count,
            current_category=decision.category,
            current_confidence=round(float(decision.confidence), 4),
        )

        updated_prior_questions = prior_questions + filtered_questions

        return {
            "questions": filtered_questions,
            "prior_questions": updated_prior_questions,
            "assistant_message": assistant_msg,
            "classification": cls_row,
            "status": next_status,
            "llm_failed": False,
        }

    def _handle_llm_failure(self, case_id: str, turn_count: int, reason: str) -> dict[str, Any]:
        msg = "Automated intake could not complete due to an LLM failure; escalated for human review."
        self.store.record_audit_event(
            case_id,
            event_type="needs_human",
            actor="system",
            details={"reason": "llm_failure", "error": reason[:300]},
        )
        self.store.add_message(case_id, "assistant", msg, turn_count)
        self.store.update_case(case_id, status="needs_human", turn_count=turn_count)
        return {
            "questions": [],
            "assistant_message": msg,
            "status": "needs_human",
            "llm_failed": True,
            "failure_reason": reason,
        }

    def run_turn(self, case_id: str, user_message: str, title: Optional[str] = None) -> IntakeGraphState:
        """Execute one intake/classification turn and persist checkpoint state."""
        case = self.store.get_case(case_id)
        if case is None:
            raise KeyError(f"Case {case_id} not found")

        next_turn = int(case["turn_count"]) + 1
        self.store.add_message(case_id, "user", user_message, next_turn)
        self.store.update_case(
            case_id,
            turn_count=next_turn,
            append_search_text=user_message if next_turn > 1 else None,
        )
        self.store.record_audit_event(
            case_id,
            event_type="message_received",
            actor="user",
            details={"turn_number": next_turn, "length": len(user_message)},
        )

        config = {"configurable": {"thread_id": case["thread_id"]}}
        initial_state: IntakeGraphState = {
            "case_id": case_id,
            "turn_count": next_turn,
            "latest_user_message": user_message,
            "case_title": title or case["title"],
        }

        with self.store.checkpointer() as saver:
            graph = self._build_graph(saver)
            final_state = graph.invoke(initial_state, config=config)
        return final_state

    def get_checkpoint_state(self, thread_id: str) -> dict[str, Any]:
        """Load the latest LangGraph checkpoint values for a thread."""
        config = {"configurable": {"thread_id": thread_id}}
        with self.store.checkpointer() as saver:
            graph = self._build_graph(saver)
            snapshot = graph.get_state(config)
            return dict(snapshot.values) if snapshot and snapshot.values else {}
