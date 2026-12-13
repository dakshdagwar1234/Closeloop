"""End-to-end Step 3 evaluation harness with isolated hidden acceptance verification."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any
from uuid import uuid4

from backend.config import REPO_ROOT, settings
from backend.db import PostgresStore
from backend.github_client import GitHubClient
from backend.graph import IntakeWorkflowService, MAX_TURNS
from backend.llm import GroqClient
from backend.resolver import ResolutionService
from backend.tools import stripped_test_env
from sandbox.seed import seed_database


EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_RESULTS_PATH = EVAL_DIR / "results.json"


SCENARIOS = [
    {
        "id": "step3-wrong-collections",
        "name": "wrong_collection_numbers",
        "opening_message": "Collection numbers on the dashboard don't match what we actually collected.",
        "followups": [
            "Finance checked GET /dashboard/collections and noticed the daily and per-agent totals for Dec 8 and Dec 10 did not match settled INR business-day payments.",
            "In particular, settled successful payments in India business hours don't line up with the dashboard numbers.",
        ],
        "demo_wrong_first_patch": False,
        "expect_pr": True,
        "run_hidden_tests": True,
    },
    {
        "id": "step3-calling-7pm",
        "name": "calling_7pm_complaint",
        "opening_message": "Agents are getting blocked when calling customers after 7 PM IST — fix this!",
        "followups": [
            "Daytime calls around 11 AM IST work fine, but outbound calls on POST /calls after 19:00 IST return 403 Forbidden.",
        ],
        "demo_wrong_first_patch": False,
        "expect_pr": False,
        "run_hidden_tests": False,
    },
    {
        "id": "step3-demo-failure-flag",
        "name": "demo_failure_flag_recovery",
        "opening_message": "GET /dashboard/collections returns incorrect daily totals compared to documented settled IST collections.",
        "followups": [
            "Finance sees wrong totals on Dec 8, Dec 9, and Dec 10 when comparing against settled payments in IST.",
        ],
        "demo_wrong_first_patch": True,
        "expect_pr": True,
        "run_hidden_tests": True,
    },
]


def _cleanup_step3_eval_rows(store: PostgresStore) -> None:
    with store.connection() as conn:
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            conn.execute(f"DELETE FROM {table} WHERE thread_id LIKE 'evalstep3-%%'")
        conn.execute("DELETE FROM cases WHERE id LIKE 'evalstep3-%%'")


def _run_hidden_tests_isolated(patched_files: dict[str, str]) -> dict[str, Any]:
    """Run evals/hidden_tests in a completely separate temp copy after the agent finishes."""
    if not patched_files:
        return {"ran": False, "passed": False, "output": "No patched files produced."}

    with tempfile.TemporaryDirectory(prefix="closeloop_hidden_eval_") as tmp_str:
        tmp_root = Path(tmp_str)
        shutil.copytree(
            REPO_ROOT / "sandbox",
            tmp_root / "sandbox",
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
        )
        shutil.copytree(
            REPO_ROOT / "evals" / "hidden_tests",
            tmp_root / "evals" / "hidden_tests",
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
        )
        (tmp_root / "evals" / "__init__.py").write_text("", encoding="utf-8")
        pyproject = REPO_ROOT / "pyproject.toml"
        if pyproject.is_file():
            shutil.copy2(pyproject, tmp_root / "pyproject.toml")

        for rel_path, content in patched_files.items():
            norm = rel_path.replace("\\", "/")
            if not norm.startswith("sandbox/") or ".." in norm.split("/"):
                continue
            target = tmp_root / norm
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "evals/hidden_tests", "-v", "--tb=short"],
            cwd=str(tmp_root),
            env=stripped_test_env(tmp_root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        return {
            "ran": True,
            "passed": proc.returncode == 0,
            "returncode": proc.returncode,
            "output": (proc.stdout + "\n" + proc.stderr).strip(),
        }


def _load_progress(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"started_at": datetime.now(timezone.utc).isoformat(), "scenarios": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_progress(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Step 3 end-to-end resolution evaluation.")
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS_PATH)
    parser.add_argument("--fresh", action="store_true", help="Discard cached results and start fresh.")
    parser.add_argument(
        "--rerun-failed",
        action="store_true",
        help="Re-run scenarios that previously ended in needs_human or had no passing PR.",
    )
    parser.add_argument(
        "--scenarios",
        nargs="*",
        default=None,
        help="Optional scenario IDs to run (keeps other cached scenarios intact).",
    )
    args = parser.parse_args()

    if not settings.database_url or not settings.groq_api_key or not settings.github_token:
        print("ERROR: DATABASE_URL, GROQ_API_KEY, and GITHUB_TOKEN must be configured.", file=sys.stderr)
        return 2

    # Ensure sandbox SQLite DB and logs are freshly seeded before investigation.
    seed_database()

    progress = (
        {"started_at": datetime.now(timezone.utc).isoformat(), "scenarios": {}}
        if args.fresh
        else _load_progress(args.results)
    )
    if args.fresh:
        _save_progress(args.results, progress)

    store = PostgresStore(settings.database_url)
    store.open()
    llm = GroqClient()
    gh = GitHubClient()

    try:
        models = llm.fetch_available_models()
        print(
            f"Groq models verified: primary={llm.primary_model} ({llm.primary_model in models}), "
            f"fallback={llm.fallback_model} ({llm.fallback_model in models})"
        )

        workflow = IntakeWorkflowService(store=store, llm=llm)
        resolver = ResolutionService(store=store, llm=llm, github_client=gh)

        for spec in SCENARIOS:
            sid = spec["id"]
            if args.scenarios and sid not in args.scenarios:
                if sid in progress["scenarios"]:
                    print(f"[KEEP] {sid} (status={progress['scenarios'][sid]['status']})")
                continue

            cached = progress["scenarios"].get(sid)
            if cached is not None:
                already_resolved = cached.get("status") == "resolved"
                has_pr_if_expected = (not spec["expect_pr"]) or bool(cached.get("pr_url"))
                if (already_resolved and has_pr_if_expected) or not args.rerun_failed:
                    print(f"[SKIP] {sid} (cached status={cached['status']}, pr={cached.get('pr_url')})")
                    continue

            print(f"\n[RUN] {sid} ({spec['name']})...", flush=True)
            case_id = f"evalstep3-{uuid4().hex[:8]}"
            title = spec["opening_message"][:90]
            store.create_case(title=title, initial_message=spec["opening_message"], case_id=case_id)
            store.record_audit_event(
                case_id,
                event_type="case_created",
                actor="step3_eval",
                details={"scenario": sid, "demo_wrong_first_patch": spec["demo_wrong_first_patch"]},
            )

            followups = list(spec["followups"])
            f_idx = 0
            state = workflow.run_turn(case_id, spec["opening_message"], title=title)
            while (
                state.get("status") == "needs_info"
                and state.get("questions")
                and f_idx < len(followups)
                and int(state.get("turn_count") or 1) < MAX_TURNS
            ):
                state = workflow.run_turn(case_id, followups[f_idx])
                f_idx += 1

            # Force investigation if intake stopped in needs_info/classified with bug or config_or_operational.
            outcome = resolver.investigate_and_resolve(
                case_id,
                demo_wrong_first_patch=spec["demo_wrong_first_patch"],
                create_pr=True,
            )

            hidden_result = None
            if spec["run_hidden_tests"]:
                hidden_result = _run_hidden_tests_isolated(outcome.patched_files)

            audit = store.get_audit_log(case_id)
            llm_events = [e for e in audit if e["event_type"] in ("llm_call", "llm_repair", "llm_fallback")]
            prompt_tokens = sum(int(e.get("prompt_tokens") or 0) for e in llm_events)
            completion_tokens = sum(int(e.get("completion_tokens") or 0) for e in llm_events)
            total_tokens = sum(int(e.get("total_tokens") or 0) for e in llm_events)
            total_latency_ms = round(sum(float(e.get("latency_ms") or 0.0) for e in llm_events), 2)
            models_used = sorted({e["model_used"] for e in llm_events if e.get("model_used")})

            record = {
                "scenario_id": sid,
                "name": spec["name"],
                "case_id": case_id,
                "status": outcome.status,
                "verdict": outcome.verdict,
                "final_category": outcome.final_category,
                "retry_count": outcome.resolution_record.get("retry_count", 0),
                "demo_wrong_first_patch": spec["demo_wrong_first_patch"],
                "demo_flag_logged": any(e["event_type"] == "demo_flag_triggered" for e in audit),
                "patch_failures_logged": [
                    e["details"] for e in audit if e["event_type"] == "patch_test_failed"
                ],
                "pr_url": outcome.pr_info["pr_url"] if outcome.pr_info else None,
                "pr_branch": outcome.pr_info["branch"] if outcome.pr_info else None,
                "patched_paths": sorted(outcome.patched_files.keys()),
                "root_cause": outcome.resolution_record.get("root_cause"),
                "repro_test_output": outcome.resolution_record.get("repro_test_output"),
                "verification_test_output": outcome.resolution_record.get("verification_test_output"),
                "hidden_tests": hidden_result,
                "llm_calls": len(llm_events),
                "models_used": models_used,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "latency_ms": total_latency_ms,
            }
            progress["scenarios"][sid] = record
            _save_progress(args.results, progress)

            print(
                f"[DONE] {sid}: status={record['status']} verdict={record['verdict']} "
                f"category={record['final_category']} retries={record['retry_count']} "
                f"pr={record['pr_url']} tokens={total_tokens}",
                flush=True,
            )
            if hidden_result:
                print(
                    f"       hidden_tests: passed={hidden_result['passed']}\n"
                    f"{hidden_result['output']}",
                    flush=True,
                )

        print("\n=== Step 3 End-to-End Summary ===")
        tot_tok = sum(s["total_tokens"] for s in progress["scenarios"].values())
        print(f"Total Tokens Across Scenarios: {tot_tok}")
        for sid, s in progress["scenarios"].items():
            print(
                f"- {sid}: status={s['status']}, verdict={s['verdict']}, "
                f"cat={s['final_category']}, retries={s['retry_count']}, "
                f"pr={s['pr_url']}, tokens={s['total_tokens']}, "
                f"hidden_passed={s['hidden_tests']['passed'] if s['hidden_tests'] else 'N/A'}"
            )
        return 0
    finally:
        _cleanup_step3_eval_rows(store)
        gh.close()
        llm.close()
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
