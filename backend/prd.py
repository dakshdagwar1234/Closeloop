"""Step 4 PRD discovery, versioning, diff calculation, and stakeholder conflict service."""

import json
from typing import Any, Optional

from fastapi import HTTPException

from backend.auth import AuthUser
from backend.db import PostgresStore
from backend.graph import StructuredLLM, _log_llm_attempts
from backend.llm import LLMCallFailedError, LLMQuotaExhaustedError
from backend.schemas import ConflictDetectionLLMOutput, PRDDraftLLMOutput, PRDDocument
from backend.tools import search_docs


PRD_DRAFT_SYSTEM_PROMPT = """You are the CloseLoop product requirements analyst.
Given a feature/enhancement case, facts, existing sandbox capabilities, stakeholder inputs, and any prior PRD version:
1. Challenge any proposed solution (ask why that solution vs underlying problem).
2. Ask concise discovery questions (up to 4) about missing business problem, target users, current process, and measurable baseline. Never re-ask known or declined items.
3. Check existing sandbox capabilities and propose 2-3 concrete alternatives (pros/cons).
4. Draft/update a structured PRD:
   - Keep unknown problem, users, current_process, or baseline as "TBD" — NEVER invent facts or baseline numbers.
   - Draft concrete acceptance_criteria, edge_cases, and metrics derived from the stated request and mark EACH drafted item with "Proposed - needs stakeholder confirmation: ...".
5. Preserve ALL existing "agreed" requirements and their exact REQ-N IDs from previous_prd unless explicitly changed by a resolved conflict decision.

Return ONLY valid JSON:
{
  "discovery_questions": ["targeted questions covering problem/users/current_process/baseline"],
  "existing_capabilities": ["relevant existing sandbox capabilities"],
  "alternatives": [{"option": "...", "pros": "...", "cons": "..."}],
  "prd": {
    "problem": "string or TBD",
    "users": "string or TBD",
    "current_process": "string or TBD",
    "baseline": "string or TBD",
    "scope": ["..."],
    "out_of_scope": ["..."],
    "requirements": [
      {"id": "REQ-1", "text": "...", "source": "requester|stakeholder|conflict_resolution", "priority": "must|should|could", "status": "agreed|proposed"}
    ],
    "edge_cases": ["..."],
    "open_questions": ["..."],
    "acceptance_criteria": ["..."],
    "metrics": ["..."]
  }
}"""


CONFLICT_CHECK_SYSTEM_PROMPT = """You detect contradictions between a new stakeholder statement and existing PRD requirements or prior stakeholder positions.
Return ONLY valid JSON:
{
  "has_conflict": true|false,
  "topic": "short topic name",
  "existing_author_name": "name of prior author/source or null",
  "existing_position_text": "conflicting existing position/requirement or null",
  "proposed_options": [
    {"option": "concrete resolution option", "impact": "tradeoff or impact"}
  ]
}

Rules:
- has_conflict=true ONLY when the new stakeholder statement directly contradicts or opposes an existing requirement, scope rule, or prior stakeholder statement (not merely adding complementary detail).
- When has_conflict=true, provide 2-3 balanced proposed_options."""


def compute_prd_diff(prev_content: Optional[dict[str, Any]], new_content: dict[str, Any]) -> dict[str, Any]:
    """Compute a deterministic structured diff between two PRD versions."""
    if not prev_content:
        reqs = new_content.get("requirements") or []
        return {
            "is_initial": True,
            "changed_fields": list(new_content.keys()),
            "added_requirements": [r["id"] for r in reqs],
            "updated_requirements": [],
            "preserved_agreed_ids": [],
            "open_questions_added": list(new_content.get("open_questions") or []),
            "open_questions_resolved": [],
        }

    changed_fields: list[str] = []
    for field in (
        "problem",
        "users",
        "current_process",
        "baseline",
        "scope",
        "out_of_scope",
        "edge_cases",
        "acceptance_criteria",
        "metrics",
    ):
        if prev_content.get(field) != new_content.get(field):
            changed_fields.append(field)

    prev_reqs = {r["id"]: r for r in (prev_content.get("requirements") or [])}
    new_reqs = {r["id"]: r for r in (new_content.get("requirements") or [])}

    added_reqs = [rid for rid in new_reqs if rid not in prev_reqs]
    updated_reqs = [
        rid for rid in new_reqs if rid in prev_reqs and new_reqs[rid] != prev_reqs[rid]
    ]
    preserved_agreed = [
        rid
        for rid, req in prev_reqs.items()
        if req.get("status") == "agreed" and new_reqs.get(rid) == req
    ]

    prev_qs = set(prev_content.get("open_questions") or [])
    new_qs = set(new_content.get("open_questions") or [])

    return {
        "is_initial": False,
        "changed_fields": changed_fields,
        "added_requirements": added_reqs,
        "updated_requirements": updated_reqs,
        "preserved_agreed_ids": preserved_agreed,
        "open_questions_added": sorted(new_qs - prev_qs),
        "open_questions_resolved": sorted(prev_qs - new_qs),
    }


def _mark_proposed_items(items: list[str]) -> list[str]:
    marker = "Proposed - needs stakeholder confirmation"
    cleaned = [str(i).strip() for i in items if str(i).strip()]
    if not cleaned:
        return [f"{marker}: TBD"]
    result: list[str] = []
    for item in cleaned:
        if marker.lower() in item.lower():
            result.append(item)
        else:
            result.append(f"{marker}: {item}")
    return result


def _preserve_agreed_requirements(
    prev_content: Optional[dict[str, Any]],
    new_prd: PRDDocument,
    *,
    overridden_topics: Optional[list[str]] = None,
) -> PRDDocument:
    """Ensure prior agreed requirements are preserved and drafted AC/edge cases/metrics are marked."""
    data = new_prd.model_dump()
    for scalar in ("problem", "users", "current_process", "baseline"):
        if not (data.get(scalar) or "").strip():
            data[scalar] = "TBD"
    if not data.get("scope"):
        data["scope"] = ["TBD"]
    for proposed_field in ("edge_cases", "acceptance_criteria", "metrics"):
        data[proposed_field] = _mark_proposed_items(data.get(proposed_field) or [])

    if prev_content:
        prev_reqs = prev_content.get("requirements") or []
        by_id = {r["id"]: r for r in data["requirements"]}
        for old_req in prev_reqs:
            if old_req.get("status") == "agreed":
                rid = old_req["id"]
                if rid not in by_id:
                    data["requirements"].append(old_req)
                elif not overridden_topics:
                    # Keep agreed requirement intact when no conflict resolution changed it.
                    by_id[rid].update(old_req)

    return PRDDocument.model_validate(data)


class PRDService:
    """Manages PRD discovery, versioned drafting, diffs, and stakeholder conflicts."""

    def __init__(self, store: PostgresStore, llm: StructuredLLM) -> None:
        self.store = store
        self.llm = llm

    def _require_feature_or_enhancement(self, case: dict[str, Any]) -> None:
        cat = case.get("current_category")
        if cat not in ("feature", "enhancement"):
            raise HTTPException(
                status_code=400,
                detail=f"PRD flow applies only to 'feature' or 'enhancement' cases (current: {cat}).",
            )

    def discover_or_update_prd(
        self,
        case_id: str,
        user: AuthUser,
        *,
        additional_context: Optional[str] = None,
        conflict_resolution_note: Optional[str] = None,
    ) -> dict[str, Any]:
        case = self.store.get_case(case_id)
        if case is None:
            raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
        self._require_feature_or_enhancement(case)

        if additional_context and additional_context.strip():
            next_turn = int(case["turn_count"]) + 1
            self.store.add_message(case_id, "user", additional_context.strip(), next_turn)
            self.store.update_case(
                case_id,
                turn_count=next_turn,
                append_search_text=additional_context.strip(),
            )
            self.store.record_audit_event(
                case_id,
                event_type="prd_context_added",
                actor=user.username,
                details={"user_id": user.id, "role": user.role},
            )

        messages = self.store.get_messages(case_id)
        facts = self.store.get_facts(case_id)
        known_facts = {f["fact_key"]: f["fact_value"] for f in facts if f["status"] == "known"}
        unknown_keys = [f["fact_key"] for f in facts if f["status"] == "unknown"]

        versions = self.store.get_prd_versions(case_id)
        prev_ver = versions[-1] if versions else None
        prev_content = prev_ver["content"] if prev_ver else None

        resolved_conflicts = self.store.get_conflicts(case_id, status="resolved")

        doc_query = f"{case['title']} {' '.join(m['content'][:120] for m in messages[-3:])}"
        existing_docs = search_docs(doc_query, max_results=3, max_chars_per_result=320)

        payload = {
            "case_title": case["title"],
            "category": case.get("current_category"),
            "known_facts": known_facts,
            "unknown_items": unknown_keys,
            "conversation": [
                {"role": m["role"], "turn": m["turn_number"], "text": m["content"][:320]}
                for m in messages[-8:]
            ],
            "existing_sandbox_docs": existing_docs,
            "previous_prd": prev_content,
            "resolved_conflicts": [
                {
                    "topic": c["topic"],
                    "decision": c["decision"],
                    "reason": c["decision_reason"],
                }
                for c in resolved_conflicts
            ],
            "conflict_resolution_note": conflict_resolution_note,
        }

        try:
            res = self.llm.structured_call(
                messages=[
                    {"role": "system", "content": PRD_DRAFT_SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
                ],
                response_model=PRDDraftLLMOutput,
                max_completion_tokens=950,
            )
            _log_llm_attempts(self.store, case_id, "prd_agent", res.attempts)
        except LLMQuotaExhaustedError as exc:
            _log_llm_attempts(self.store, case_id, "prd_agent", exc.attempts)
            raise HTTPException(
                status_code=429,
                detail=f"Groq quota exhausted: {exc}",
            ) from exc
        except LLMCallFailedError as exc:
            _log_llm_attempts(self.store, case_id, "prd_agent", exc.attempts)
            raise HTTPException(
                status_code=503,
                detail=f"PRD generation failed after retries: {exc}",
            ) from exc

        draft: PRDDraftLLMOutput = res.data
        overridden = [c["topic"] for c in resolved_conflicts] if conflict_resolution_note else None
        clean_prd = _preserve_agreed_requirements(
            prev_content,
            draft.prd,
            overridden_topics=overridden,
        ).model_dump()

        diff = compute_prd_diff(prev_content, clean_prd)
        prd_row = self.store.create_prd_version(
            case_id,
            content=clean_prd,
            diff_from_previous=diff,
            discovery_questions=draft.discovery_questions,
            existing_capabilities=draft.existing_capabilities,
            alternatives=[a.model_dump() for a in draft.alternatives],
            created_by=user.id,
            model_used=res.model_used,
        )

        if case.get("status") not in ("approved", "in_progress", "ready_for_confirmation", "confirmed"):
            self.store.update_case(case_id, status="prd_draft")

        self.store.record_audit_event(
            case_id,
            event_type="prd_version_created",
            actor=user.username,
            model_used=res.model_used,
            details={
                "version_number": prd_row["version_number"],
                "changed_fields": diff["changed_fields"],
                "added_requirements": diff["added_requirements"],
                "preserved_agreed_ids": diff["preserved_agreed_ids"],
            },
        )
        return prd_row

    def submit_stakeholder_feedback(
        self,
        case_id: str,
        stakeholder: AuthUser,
        *,
        statement: str,
        topic: Optional[str] = None,
    ) -> dict[str, Any]:
        case = self.store.get_case(case_id)
        if case is None:
            raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
        self._require_feature_or_enhancement(case)

        versions = self.store.get_prd_versions(case_id)
        if not versions:
            raise HTTPException(
                status_code=409,
                detail="Generate an initial PRD version before submitting stakeholder feedback.",
            )
        current_prd = versions[-1]

        prior_feedback = [
            e["details"]
            for e in self.store.get_audit_log(case_id)
            if e["event_type"] == "stakeholder_feedback_received"
        ]

        self.store.record_audit_event(
            case_id,
            event_type="stakeholder_feedback_received",
            actor=stakeholder.username,
            details={
                "author_id": stakeholder.id,
                "author_name": stakeholder.display_name,
                "topic": topic,
                "statement": statement,
            },
        )

        payload = {
            "topic_hint": topic,
            "new_stakeholder": {
                "author_id": stakeholder.id,
                "author_name": stakeholder.display_name,
                "statement": statement,
            },
            "current_prd_requirements": current_prd["content"].get("requirements", []),
            "current_prd_scope": current_prd["content"].get("scope", []),
            "prior_stakeholder_statements": prior_feedback[-6:],
        }

        try:
            res = self.llm.structured_call(
                messages=[
                    {"role": "system", "content": CONFLICT_CHECK_SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
                ],
                response_model=ConflictDetectionLLMOutput,
                max_completion_tokens=450,
            )
            _log_llm_attempts(self.store, case_id, "prd_agent", res.attempts)
        except LLMQuotaExhaustedError as exc:
            _log_llm_attempts(self.store, case_id, "prd_agent", exc.attempts)
            raise HTTPException(
                status_code=429,
                detail=f"Groq quota exhausted: {exc}",
            ) from exc
        except LLMCallFailedError as exc:
            _log_llm_attempts(self.store, case_id, "prd_agent", exc.attempts)
            raise HTTPException(
                status_code=503,
                detail=f"Conflict detection failed after retries: {exc}",
            ) from exc

        check: ConflictDetectionLLMOutput = res.data
        if check.has_conflict:
            prior_author_id = None
            prior_author_name = check.existing_author_name or "Requester / Earlier PRD"
            for fb in reversed(prior_feedback):
                if fb.get("author_name") == prior_author_name or not prior_author_id:
                    prior_author_id = fb.get("author_id")
                    if not check.existing_author_name and fb.get("author_name"):
                        prior_author_name = fb["author_name"]
                    break

            options = [o.model_dump() for o in check.proposed_options] or [
                {"option": "Adopt existing PRD position", "impact": "Preserves baseline scope"},
                {"option": f"Adopt {stakeholder.display_name}'s position", "impact": "Updates scope to match new input"},
            ]

            conflict_row = self.store.create_conflict(
                case_id,
                prd_version_id=current_prd["id"],
                topic=topic or check.topic,
                position_a_author_id=prior_author_id,
                position_a_author_name=prior_author_name,
                position_a_text=check.existing_position_text or "Existing PRD requirement",
                position_b_author_id=stakeholder.id,
                position_b_author_name=stakeholder.display_name,
                position_b_text=statement,
                proposed_options=options,
            )
            self.store.record_audit_event(
                case_id,
                event_type="conflict_detected",
                actor=stakeholder.username,
                model_used=res.model_used,
                details={
                    "conflict_id": conflict_row["id"],
                    "topic": conflict_row["topic"],
                    "position_a_author": prior_author_name,
                    "position_b_author": stakeholder.display_name,
                },
            )
            return {
                "conflict_detected": True,
                "conflict": conflict_row,
                "prd_version": current_prd,
            }

        # No contradiction: incorporate feedback into a new PRD version.
        updated_prd = self.discover_or_update_prd(
            case_id,
            stakeholder,
            additional_context=f"Stakeholder ({stakeholder.display_name}): {statement}",
        )
        return {
            "conflict_detected": False,
            "conflict": None,
            "prd_version": updated_prd,
        }

    def resolve_conflict(
        self,
        case_id: str,
        conflict_id: int,
        decider: AuthUser,
        *,
        chosen_option: str,
        decision: str,
        reason: str,
    ) -> dict[str, Any]:
        case = self.store.get_case(case_id)
        if case is None:
            raise HTTPException(status_code=404, detail=f"Case {case_id} not found")

        existing = [c for c in self.store.get_conflicts(case_id) if c["id"] == conflict_id]
        if not existing:
            raise HTTPException(status_code=404, detail=f"Conflict {conflict_id} not found")
        if existing[0]["status"] == "resolved":
            raise HTTPException(status_code=409, detail=f"Conflict {conflict_id} is already resolved")

        resolved = self.store.resolve_conflict(
            case_id,
            conflict_id,
            chosen_option=chosen_option,
            decision=decision,
            reason=reason,
            decided_by=decider.id,
        )
        self.store.record_audit_event(
            case_id,
            event_type="conflict_resolved",
            actor=decider.username,
            details={
                "conflict_id": conflict_id,
                "chosen_option": chosen_option,
                "decision": decision,
                "reason": reason,
            },
        )

        new_prd = self.discover_or_update_prd(
            case_id,
            decider,
            conflict_resolution_note=(
                f"Resolved conflict '{existing[0]['topic']}' by {decider.display_name}: "
                f"{decision} (reason: {reason})"
            ),
        )
        return {"conflict": resolved, "prd_version": new_prd}
