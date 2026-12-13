"""Resumable evaluation runner for the CloseLoop intake & classification agent."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

from backend.config import settings
from backend.db import PostgresStore
from backend.graph import IntakeWorkflowService, MAX_TURNS
from backend.llm import GroqClient


EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_CASES_PATH = EVAL_DIR / "cases.json"
DEFAULT_RESULTS_PATH = EVAL_DIR / "results.json"
CATEGORIES = ["bug", "enhancement", "feature", "config_or_operational", "duplicate"]


def _normalize_q(text: str) -> str:
    return " ".join(text.lower().strip().rstrip("?").split())


def _count_repeated_questions(
    questions_by_turn: list[list[str]],
    unknown_keys: set[str],
) -> int:
    seen: set[str] = set()
    repeats = 0
    unknown_tokens = [k.replace("_", " ") for k in unknown_keys]
    for turn_qs in questions_by_turn:
        for q in turn_qs:
            norm = _normalize_q(q)
            if not norm:
                continue
            if norm in seen or any(tok and tok in norm for tok in unknown_tokens):
                repeats += 1
            seen.add(norm)
    return repeats


def cleanup_eval_data(store: PostgresStore, seed_case_ids: list[str] | None = None) -> None:
    """Remove only eval-created and eval-reference rows; never delete non-eval user data."""
    explicit_ids = list(seed_case_ids or [])
    with store.connection() as conn:
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            conn.execute(
                f"""
                DELETE FROM {table}
                WHERE thread_id LIKE 'evalrun-%%'
                   OR thread_id LIKE 'eval-ref-%%'
                   OR thread_id LIKE 'eval-holdout-ref-%%'
                   OR thread_id = ANY(%s)
                """,
                (explicit_ids,),
            )
        conn.execute(
            """
            DELETE FROM cases
            WHERE id LIKE 'evalrun-%%'
               OR id LIKE 'eval-ref-%%'
               OR id LIKE 'eval-holdout-ref-%%'
               OR id = ANY(%s)
            """,
            (explicit_ids,),
        )


def _seed_reference_cases(
    store: PostgresStore,
    seed_catalog: dict[str, dict[str, Any]],
    reference_ids: list[str],
) -> list[str]:
    seeded_ids: list[str] = []
    for ref_id in reference_ids:
        item = seed_catalog.get(ref_id)
        if item is None:
            raise KeyError(f"Declared reference_case '{ref_id}' not found in seed_cases")
        store.create_case(
            title=item["title"],
            initial_message=item["initial_message"],
            case_id=item["id"],
        )
        store.update_case(
            item["id"],
            status="classified",
            turn_count=1,
            current_category=item["category"],
            current_confidence=item["confidence"],
        )
        store.record_classification(
            item["id"],
            category=item["category"],
            confidence=item["confidence"],
            evidence=[item["initial_message"]],
            what_would_change="N/A (seeded reference case)",
            reasoning="Seeded reference case for duplicate detection.",
            duplicate_of_case_id=None,
            model_used="seed",
            turn_number=1,
        )
        seeded_ids.append(item["id"])
    return seeded_ids


def _load_progress(results_path: Path) -> dict[str, Any]:
    if not results_path.exists():
        return {"run_started_at": datetime.now(timezone.utc).isoformat(), "results": {}}
    return json.loads(results_path.read_text(encoding="utf-8"))


def _save_progress(results_path: Path, payload: dict[str, Any]) -> None:
    results_path.parent.mkdir(parents=True, exist_ok=True)
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    results_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def run_single_case(
    store: PostgresStore,
    workflow: IntakeWorkflowService,
    case_spec: dict[str, Any],
    *,
    seed_catalog: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    cleanup_eval_data(store, list(seed_catalog.keys()))
    declared_refs = list(case_spec.get("reference_cases") or [])
    if declared_refs:
        _seed_reference_cases(store, seed_catalog, declared_refs)

    eval_case_id = f"evalrun-{case_spec['id']}"
    title = case_spec["opening_message"][:90]
    store.create_case(title=title, initial_message=case_spec["opening_message"], case_id=eval_case_id)
    store.record_audit_event(
        eval_case_id,
        event_type="case_created",
        actor="eval_runner",
        details={"eval_id": case_spec["id"], "reference_cases": declared_refs},
    )

    followups = list(case_spec.get("followups") or [])
    followup_idx = 0
    questions_by_turn: list[list[str]] = []

    state = workflow.run_turn(eval_case_id, case_spec["opening_message"], title=title)
    questions = list(state.get("questions") or [])
    questions_by_turn.append(questions)

    while (
        state.get("status") == "needs_info"
        and questions
        and followup_idx < len(followups)
        and int(state.get("turn_count") or 1) < MAX_TURNS
    ):
        reply = followups[followup_idx]
        followup_idx += 1
        state = workflow.run_turn(eval_case_id, reply)
        questions = list(state.get("questions") or [])
        questions_by_turn.append(questions)

    case_row = store.get_case(eval_case_id)
    facts = store.get_facts(eval_case_id)
    classifications = store.get_classifications(eval_case_id)
    audit_log = store.get_audit_log(eval_case_id)

    unknown_keys = {f["fact_key"] for f in facts if f["status"] == "unknown"}
    repeated_questions = _count_repeated_questions(questions_by_turn, unknown_keys)

    current_cls = classifications[-1] if classifications else None
    predicted_category = current_cls["category"] if current_cls else None
    model_used = current_cls["model_used"] if current_cls else None

    llm_events = [
        e for e in audit_log if e["event_type"] in ("llm_call", "llm_repair", "llm_fallback")
    ]
    prompt_tokens = sum(int(e.get("prompt_tokens") or 0) for e in llm_events)
    completion_tokens = sum(int(e.get("completion_tokens") or 0) for e in llm_events)
    total_tokens = sum(int(e.get("total_tokens") or 0) for e in llm_events)
    total_latency_ms = round(sum(float(e.get("latency_ms") or 0.0) for e in llm_events), 2)
    models_invoked = sorted({e["model_used"] for e in llm_events if e.get("model_used")})

    dup_check = state.get("duplicate_check")

    return {
        "id": case_spec["id"],
        "name": case_spec["name"],
        "expected_category": case_spec["expected_category"],
        "predicted_category": predicted_category,
        "correct": predicted_category == case_spec["expected_category"],
        "status": case_row["status"] if case_row else "unknown",
        "confidence": current_cls["confidence"] if current_cls else None,
        "duplicate_check": dup_check,
        "model_used": model_used,
        "models_invoked": models_invoked,
        "turns": case_row["turn_count"] if case_row else 0,
        "repeated_questions": repeated_questions,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "latency_ms": total_latency_ms,
        "llm_calls": [
            {
                "event_type": e["event_type"],
                "model_used": e["model_used"],
                "prompt_tokens": e["prompt_tokens"],
                "completion_tokens": e["completion_tokens"],
                "total_tokens": e["total_tokens"],
                "latency_ms": e["latency_ms"],
                "details": e["details"],
            }
            for e in llm_events
        ],
        "reasoning": current_cls["reasoning"] if current_cls else None,
        "error": state.get("failure_reason"),
        "completed": (case_row["status"] != "needs_human") if case_row else False,
    }


def _print_confusion_matrix(items: list[dict[str, Any]]) -> None:
    pred_cols = list(CATEGORIES)
    if any(r.get("predicted_category") not in CATEGORIES for r in items):
        pred_cols.append("other/none")

    matrix: dict[str, dict[str, int]] = {
        exp: {pred: 0 for pred in pred_cols} for exp in CATEGORIES
    }
    for r in items:
        exp = r["expected_category"]
        pred = r.get("predicted_category")
        col = pred if pred in CATEGORIES else "other/none"
        if exp in matrix:
            matrix[exp][col] += 1

    print("\n--- Confusion Matrix (rows=expected, cols=predicted) ---")
    header = f"{'expected / pred':<22} " + " ".join(f"{c[:10]:>10}" for c in pred_cols)
    print(header)
    for exp in CATEGORIES:
        row_str = " ".join(f"{matrix[exp][col]:>10}" for col in pred_cols)
        print(f"{exp:<22} {row_str}")


def print_summary(results: dict[str, dict[str, Any]]) -> None:
    items = list(results.values())
    if not items:
        print("No eval results recorded.")
        return

    total = len(items)
    correct = sum(1 for r in items if r["correct"])
    repeated_total = sum(int(r["repeated_questions"]) for r in items)
    turns_list = [int(r["turns"]) for r in items]
    tokens_list = [int(r["total_tokens"]) for r in items]
    latency_list = [float(r["latency_ms"]) for r in items]

    print("\n=== CloseLoop Intake Eval Summary ===")
    print(f"Cases evaluated : {total}")
    print(f"Accuracy        : {correct}/{total} ({(correct / total) * 100:.1f}%)")
    print(f"Repeated Qs     : {repeated_total}")
    print(
        f"Turns           : avg={sum(turns_list)/total:.2f}, min={min(turns_list)}, max={max(turns_list)}"
    )
    print(
        f"Total Tokens    : {sum(tokens_list)} (avg={sum(tokens_list)/total:.1f}/case)"
    )
    print(
        f"Case Latency ms : avg={sum(latency_list)/total:.1f}, min={min(latency_list):.1f}, max={max(latency_list):.1f}"
    )

    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in items:
        by_model[r.get("model_used") or "none"].append(r)

    print("\n--- Accuracy by Answering Model ---")
    for model, group in sorted(by_model.items()):
        m_correct = sum(1 for g in group if g["correct"])
        print(
            f"  {model}: {m_correct}/{len(group)} ({(m_correct / len(group)) * 100:.1f}%)"
        )

    call_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "tokens": 0, "latency_ms": 0.0}
    )
    for r in items:
        for call in r.get("llm_calls", []):
            m = call.get("model_used") or "unknown"
            call_stats[m]["calls"] += 1
            call_stats[m]["tokens"] += int(call.get("total_tokens") or 0)
            call_stats[m]["latency_ms"] += float(call.get("latency_ms") or 0.0)

    print("\n--- Per-Model Call Telemetry ---")
    for model, stats in sorted(call_stats.items()):
        avg_lat = stats["latency_ms"] / stats["calls"] if stats["calls"] else 0.0
        print(
            f"  {model}: calls={stats['calls']}, tokens={stats['tokens']}, avg_latency_ms={avg_lat:.1f}"
        )

    _print_confusion_matrix(items)

    failed = [r for r in items if not r["correct"]]
    print(f"\n--- Failed Cases ({len(failed)}) ---")
    for f in failed:
        print(
            f"  {f['id']} ({f['name']}): expected={f['expected_category']} "
            f"actual={f['predicted_category']} status={f['status']} "
            f"model={f['model_used']} conf={f['confidence']} turns={f['turns']}"
        )
        if f.get("duplicate_check"):
            print(f"    duplicate_check: {f['duplicate_check']}")
        if f.get("reasoning"):
            print(f"    reasoning: {f['reasoning']}")
        if f.get("error"):
            print(f"    error: {f['error']}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run CloseLoop intake & classification evals.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS_PATH)
    parser.add_argument("--fresh", action="store_true", help="Ignore saved progress and start fresh.")
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Re-run cases that previously failed with needs_human.",
    )
    parser.add_argument("--limit", type=int, default=None, help="Run at most N pending cases.")
    args = parser.parse_args()

    if not settings.database_url:
        print("ERROR: DATABASE_URL is not configured.", file=sys.stderr)
        return 2
    if not settings.groq_api_key:
        print("ERROR: GROQ_API_KEY is not configured.", file=sys.stderr)
        return 2

    dataset = json.loads(args.cases.read_text(encoding="utf-8"))
    seed_catalog = {item["id"]: item for item in dataset.get("seed_cases", [])}
    eval_cases = dataset["cases"]

    progress = (
        {"run_started_at": datetime.now(timezone.utc).isoformat(), "results": {}}
        if args.fresh
        else _load_progress(args.results)
    )
    if args.fresh:
        _save_progress(args.results, progress)

    store = PostgresStore(settings.database_url)
    store.open()
    llm = GroqClient()

    try:
        models = llm.fetch_available_models()
        print(
            f"Groq models verified: primary={llm.primary_model} "
            f"(available={llm.primary_model in models}), "
            f"fallback={llm.fallback_model} (available={llm.fallback_model in models})"
        )
        workflow = IntakeWorkflowService(store=store, llm=llm)

        ran_count = 0
        for case_spec in eval_cases:
            cid = case_spec["id"]
            existing = progress["results"].get(cid)
            if existing is not None:
                if existing.get("completed") or not args.retry_failed:
                    print(f"[SKIP] {cid} (cached: {existing.get('predicted_category')})")
                    continue

            if args.limit is not None and ran_count >= args.limit:
                break

            print(f"[RUN]  {cid} ({case_spec['name']})...", flush=True)
            res = run_single_case(
                store,
                workflow,
                case_spec,
                seed_catalog=seed_catalog,
            )
            progress["results"][cid] = res
            _save_progress(args.results, progress)
            ran_count += 1
            mark = "PASS" if res["correct"] else "FAIL"
            print(
                f"[{mark}] {cid}: expected={res['expected_category']} "
                f"actual={res['predicted_category']} model={res['model_used']} "
                f"turns={res['turns']} tokens={res['total_tokens']} latency={res['latency_ms']}ms",
                flush=True,
            )

        cleanup_eval_data(store, list(seed_catalog.keys()))
        print_summary(progress["results"])
        return 0
    finally:
        llm.close()
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
