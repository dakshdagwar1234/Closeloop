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


CLASSIFICATION_SYSTEM_PROMPT = """You are the CloseLoop triage and classification agent.
Categories:
- "bug": actual behavior contradicts documented rules/specs or causes unintended error/wrong output.
- "feature": request for a new capability not currently supported.
- "enhancement": improvement to an existing working feature (UX, formatting, convenience, speed).
- "config_or_operational": intentional configured policy/rule (e.g. documented compliance hours, limits) or config/ops adjustment. Do NOT classify a complaint about calling restrictions as "bug" if docs/config define it as intentional policy.
- "duplicate": same underlying issue as an existing case from similar_cases (set duplicate_of_case_id).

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


def build_classification_messages(
    *,
    messages: list[dict[str, Any]],
    known_facts: list[dict[str, Any]],
    unknown_items: list[dict[str, Any]],
    missing_info: list[str],
    vague_or_solution_flags: list[str],
    doc_results: list[dict[str, Any]],
    similar_cases: list[dict[str, Any]],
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
        "sandbox_docs": doc_results[:3],
        "similar_cases": similar_cases[:3],
        "conversation": convo,
    }
    return [
        {"role": "system", "content": CLASSIFICATION_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
    ]
