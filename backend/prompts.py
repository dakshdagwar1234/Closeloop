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



INVESTIGATION_PLAN_SYSTEM_PROMPT = """You are the CloseLoop bug & behavior investigator.
Given a complaint, extracted facts, and the list of readable files inside sandbox/, plan bounded read-only tool calls to inspect specifications, code, logs, and SQLite rows.
Return ONLY valid JSON:
{
  "doc_paths": ["up to 3 sandbox doc/config paths"],
  "code_reads": [{"path": "sandbox/...", "start_line": 1, "end_line": 120}],
  "sql_queries": ["up to 3 read-only SELECT queries"],
  "log_queries": ["up to 2 short keyword strings"]
}

Rules:
- Only access paths inside sandbox/ from the provided file list.
- sql_queries MUST be single-statement SELECT queries (SQLite tables: agents, customers, payments, call_attempts).
- Keep reads focused on relevant handlers and documentation."""


INVESTIGATION_VERDICT_SYSTEM_PROMPT = """You are the CloseLoop root-cause analyst.
Compare documented expected behavior against actual code, SQLite rows, and logs.
Return ONLY valid JSON:
{
  "verdict": "confirmed_bug|intentional_behavior|not_reproducible|cannot_verify",
  "final_category": "bug|feature|enhancement|config_or_operational|duplicate",
  "confidence": 0.0-1.0,
  "expected_behavior": "what sandbox docs/config specify",
  "actual_behavior": "what code, DB rows, and logs actually show",
  "root_cause": "root cause citing exact file, line numbers, DB rows, and/or logs",
  "cited_evidence": [{"source": "file:lines or table or log", "detail": "concrete observation"}],
  "hypothesis": "concise fix hypothesis if confirmed_bug, else null"
}

Strict Rules:
- Check ALL rules in the relevant specification doc (e.g., status filters, timezone/date boundaries, policy windows) against the code and DB rows so no contributing discrepancy is missed.
- If the complaint matches an intentional documented rule/config (e.g. compliance calling window), verdict MUST be "intentional_behavior" and final_category MUST be "config_or_operational".
- Only cite files, line numbers, rows, and log entries actually present in the provided evidence."""


REPRO_TEST_SYSTEM_PROMPT = """You write a standalone pytest reproduction test inside sandbox/tests/ verifying documented expected behavior against the actual sandbox service.
Return ONLY valid JSON:
{
  "filename": "test_repro_<short_topic>.py",
  "test_code": "complete valid Python pytest file"
}

Rules:
- Use FastAPI TestClient(app) with an isolated tmp_path SQLite database (using seed_database(db_path=..., log_file_path=...) or explicit SQLite setup) and app.dependency_overrides[get_config] (always restoring overrides in finally).
- Assert the exact documented expected behavior so the test FAILS on the unpatched code and PASSES once every identified discrepancy is fixed.
- Use hand-calculated expected assertions, not values computed by the app.
- Never reference evals/, docs/ at repo root, or files outside sandbox/. Keep the test fast and self-contained."""


PATCH_SYSTEM_PROMPT = """You write minimal, accurate fixes for confirmed bugs inside sandbox/ source files.
Return ONLY valid JSON:
{
  "hypothesis": "concise statement of why this edit fixes the root cause",
  "summary": "short summary of the change",
  "edits": [
    {"file_path": "sandbox/...", "old_text": "exact verbatim text from code snippet", "new_text": "replacement text"}
  ]
}

Strict Rules:
- old_text MUST match verbatim lines from the provided code snippet so search-and-replace succeeds cleanly.
- NEVER edit or delete existing tests (sandbox/tests/*), sandbox/config.yaml, sandbox/docs/*, or files outside sandbox/.
- Address every discrepancy in the root cause and any failed test feedback."""


def build_investigation_plan_messages(
    *,
    title: str,
    messages: list[dict[str, Any]],
    known_facts: list[dict[str, Any]],
    available_files: list[str],
) -> list[dict[str, str]]:
    convo = [
        {"role": m["role"], "turn": m["turn_number"], "text": m["content"][:350]}
        for m in messages[-6:]
    ]
    payload = {
        "title": title,
        "known_facts": {f["fact_key"]: f["fact_value"] for f in known_facts},
        "available_sandbox_files": available_files,
        "conversation": convo,
    }
    return [
        {"role": "system", "content": INVESTIGATION_PLAN_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
    ]


def build_investigation_verdict_messages(
    *,
    title: str,
    messages: list[dict[str, Any]],
    known_facts: list[dict[str, Any]],
    prior_category: Optional[str],
    docs_contents: list[dict[str, Any]],
    code_excerpts: list[dict[str, Any]],
    db_results: list[dict[str, Any]],
    log_entries: list[dict[str, Any]],
) -> list[dict[str, str]]:
    convo = [
        {"role": m["role"], "turn": m["turn_number"], "text": m["content"][:300]}
        for m in messages[-6:]
    ]
    payload = {
        "title": title,
        "prior_category": prior_category,
        "known_facts": {f["fact_key"]: f["fact_value"] for f in known_facts},
        "conversation": convo,
        "docs": docs_contents,
        "code": code_excerpts,
        "database_queries": db_results,
        "logs": log_entries,
    }
    return [
        {"role": "system", "content": INVESTIGATION_VERDICT_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
    ]


def build_repro_test_messages(
    *,
    expected_behavior: str,
    actual_behavior: str,
    root_cause: str,
    cited_evidence: list[dict[str, Any]],
    code_excerpts: list[dict[str, Any]],
    test_pattern_excerpt: str,
    seed_excerpt: str,
    prior_feedback: Optional[str] = None,
) -> list[dict[str, str]]:
    payload = {
        "expected_behavior": expected_behavior,
        "actual_behavior": actual_behavior,
        "root_cause": root_cause,
        "cited_evidence": cited_evidence,
        "code": code_excerpts,
        "seed_excerpt": seed_excerpt,
        "existing_test_pattern": test_pattern_excerpt,
        "prior_feedback": prior_feedback,
    }
    return [
        {"role": "system", "content": REPRO_TEST_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
    ]


def build_patch_messages(
    *,
    expected_behavior: str,
    root_cause: str,
    cited_evidence: list[dict[str, Any]],
    code_excerpts: list[dict[str, Any]],
    repro_test_code: str,
    repro_failure_output: str,
    attempt_number: int,
    previous_failures: list[dict[str, Any]],
) -> list[dict[str, str]]:
    payload = {
        "attempt_number": attempt_number,
        "expected_behavior": expected_behavior,
        "root_cause": root_cause,
        "cited_evidence": cited_evidence,
        "code": code_excerpts,
        "repro_test_code": repro_test_code[:2200],
        "repro_failure_output": repro_failure_output[-1200:],
        "previous_failed_attempts": previous_failures[-2:],
    }
    return [
        {"role": "system", "content": PATCH_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=True)},
    ]
