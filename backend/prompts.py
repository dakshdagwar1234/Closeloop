"""Compact system and user prompt builders for intake and classification."""

import json
from typing import Any, Optional


EXTRACTION_SYSTEM_PROMPT = """You are the CloseLoop intake analyst. Extract structured facts from the conversation.
Return ONLY valid JSON with keys:
- case_title: concise <=80 char summary or null
- new_facts: [{"key": "snake_case", "value": "..."}] for concrete facts newly stated by user
- unknown_items: [{"key": "snake_case", "value": "user does not know"}] if user said "I don't know", "not sure", etc.
- missing_info: [short strings] listing critical gaps needed to classify accurately
- vague_or_solution_flags: [short strings] if user uses vague terms ("broken","wrong","off","weird") without specifics OR prescribes a solution without stating the problem
- doc_search_query: short keyword query to check sandbox docs/config, or null
- similar_case_query: short keyword query to check existing similar cases, or null

Rules:
- Keep keys concise and canonical (e.g. endpoint, symptom, observed_value, expected_value, date_or_time, business_goal, requested_capability).
- Never mark an item as missing if it is already in known_facts or unknown_items."""


DUPLICATE_CHECK_SYSTEM_PROMPT = """You compare an incoming complaint against candidate existing cases to decide if it is a duplicate.
Return ONLY valid JSON:
{
  "is_duplicate": true|false,
  "matched_case_id": "exact case_id from similar_cases or null",
  "reason": "concise comparison of symptom and likely cause"
}

Strict Rules:
- Mark is_duplicate=true ONLY when an existing case shares BOTH the same symptom AND the same likely underlying cause (or the exact same requested capability/change).
- Similar topic or same endpoint alone is NOT a duplicate.
- If an existing case already tracks the same underlying defect or request, it IS a duplicate even if sandbox docs/code also confirm the defect exists.
- If not a duplicate, matched_case_id MUST be null."""


CLASSIFICATION_SYSTEM_PROMPT = """You are the CloseLoop triage and classification agent.
Categories:
- "bug": existing behaviour contradicts documented or expected behaviour.
- "enhancement": improves or extends an existing capability (e.g. an existing endpoint, response, or screen).
- "feature": a capability that does not exist in any form.
- "config_or_operational": resolved by settings, policy, or operations without new code. Do NOT classify a complaint about calling restrictions as "bug" if docs/config define it as intentional policy.
- "duplicate": same problem already tracked. Follow duplicate_check: when duplicate_check.is_duplicate is true, classify as "duplicate" with duplicate_of_case_id = duplicate_check.matched_case_id (a visible bug in code does not override an existing tracked case). When duplicate_check.is_duplicate is false, do NOT classify as "duplicate".

Return ONLY valid JSON matching:
{
  "category": "bug|feature|enhancement|config_or_operational|duplicate",
  "confidence": 0.0-1.0,
  "evidence": ["1-4 concrete facts/doc/case citations"],
  "what_would_change": "specific new fact that would change this category",
  "reasoning": "concise justification",
  "duplicate_of_case_id": "case_id or null",
  "enough_information": true|false,
  "questions": ["0 to 2 contextual questions"],
  "assistant_message": "concise reply to user"
}

Strict Rules:
- Never re-ask any item in known_facts, unknown_items, or prior_questions.
- Ask AT MOST 2 questions. If enough_information is true and confidence >= 0.75, OR turn_count >= 5, questions MUST be [].
- If user gave vague words without specifics or proposed a solution without stating the underlying problem, ask a targeted question challenging it (when turn_count < 5).
- Low confidence (< 0.75) means ask targeted missing questions (if turn_count < 5), never pretend certainty."""


def build_extraction_messages(
    *,
    messages: list[dict[str, Any]],
    known_facts: list[dict[str, Any]],
    unknown_items: list[dict[str, Any]],
    turn_count: int,
) -> list[dict[str, str]]:
    """Build compact prompt messages for intake fact extraction."""
    convo = [
        {"role": m["role"], "turn": m["turn_number"], "text": m["content"][:400]}
        for m in messages[-8:]
    ]
    payload = {
        "turn_count": turn_count,
        "known_facts": {f["fact_key"]: f["fact_value"] for f in known_facts},
        "unknown_items": [f["fact_key"] for f in unknown_items],
        "conversation": convo,
    }
    return [
        {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
    ]


def build_duplicate_check_messages(
    *,
    messages: list[dict[str, Any]],
    known_facts: list[dict[str, Any]],
    similar_cases: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Build compact prompt messages for the pre-classification duplicate check step."""
    convo = [
        {"role": m["role"], "turn": m["turn_number"], "text": m["content"][:350]}
        for m in messages[-6:]
    ]
    payload = {
        "known_facts": {f["fact_key"]: f["fact_value"] for f in known_facts},
        "conversation": convo,
        "similar_cases": similar_cases[:4],
    }
    return [
        {"role": "system", "content": DUPLICATE_CHECK_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
    ]


def build_classification_messages(
    *,
    messages: list[dict[str, Any]],
    known_facts: list[dict[str, Any]],
    unknown_items: list[dict[str, Any]],
    missing_info: list[str],
    vague_or_solution_flags: list[str],
    doc_results: list[dict[str, Any]],
    similar_cases: list[dict[str, Any]],
    duplicate_check: Optional[dict[str, Any]],
    prior_questions: list[str],
    prior_classification: Optional[dict[str, Any]],
    turn_count: int,
) -> list[dict[str, str]]:
    """Build compact prompt messages for classification and response generation."""
    convo = [
        {"role": m["role"], "turn": m["turn_number"], "text": m["content"][:350]}
        for m in messages[-8:]
    ]
    payload = {
        "turn_count": turn_count,
        "max_turns": 5,
        "known_facts": {f["fact_key"]: f["fact_value"] for f in known_facts},
        "unknown_items": [f["fact_key"] for f in unknown_items],
        "missing_info": missing_info[:5],
        "vague_or_solution_flags": vague_or_solution_flags[:3],
        "prior_questions": prior_questions[-6:],
        "prior_classification": (
            {
                "category": prior_classification["category"],
                "confidence": prior_classification["confidence"],
            }
            if prior_classification
            else None
        ),
        "duplicate_check": duplicate_check,
        "sandbox_docs": doc_results[:3],
        "similar_cases": similar_cases[:3],
        "conversation": convo,
    }
    return [
        {"role": "system", "content": CLASSIFICATION_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
    ]
