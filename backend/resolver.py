"""Step 3 bug investigation, reproduction, temp-copy verification, retry, and PR resolution service."""

from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Optional
from uuid import uuid4

from backend.config import REPO_ROOT, settings
from backend.db import PostgresStore
from backend.github_client import GitHubClient
from backend.graph import StructuredLLM, _log_llm_attempts
from backend.llm import LLMCallFailedError
from backend.prompts import (
    build_investigation_plan_messages,
    build_investigation_verdict_messages,
    build_patch_messages,
    build_repro_test_messages,
)
from backend.schemas import (
    CodePatchOutput,
    InvestigationPlanOutput,
    InvestigationVerdictOutput,
    ReproductionTestOutput,
)
from backend.tools import AuditedSandboxToolbox, SandboxPathViolationError, resolve_sandbox_path


logger = logging.getLogger("closeloop.resolver")

MAX_PATCH_RETRIES = 2
_PROTECTED_SANDBOX_FILES = frozenset({"config.yaml"})
_PROTECTED_SANDBOX_PREFIXES = ("docs/", "tests/")


class PatchGuardrailError(PermissionError):
    """Raised when a proposed patch violates sandbox edit restrictions."""


@dataclass
class ResolutionOutcome:
    """Result returned by ResolutionService (including patched files for external harnesses)."""

    case_id: str
    status: str
    verdict: str
    final_category: str
    resolution_record: dict[str, Any]
    patched_files: dict[str, str] = field(default_factory=dict)
    pr_info: Optional[dict[str, Any]] = None


def list_readable_sandbox_files(sandbox_root: Path) -> list[str]:
    """List readable non-test files inside sandbox/."""
    root = sandbox_root.resolve()
    files: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if any(part in ("__pycache__", ".pytest_cache", "data", "logs", "tests") for part in Path(rel).parts):
            continue
        if path.suffix.lower() in (".py", ".md", ".yaml", ".yml"):
            files.append(f"sandbox/{rel}")
    return files


def validate_patch_target(file_path: str, sandbox_root: Path) -> Path:
    """Ensure patch only modifies non-protected source files inside sandbox/."""
    resolved = resolve_sandbox_path(file_path, sandbox_root=sandbox_root)
    rel = resolved.relative_to(sandbox_root.resolve()).as_posix()
    if rel in _PROTECTED_SANDBOX_FILES or any(rel.startswith(p) for p in _PROTECTED_SANDBOX_PREFIXES):
        raise PatchGuardrailError(
            f"Patching protected file '{file_path}' is forbidden (tests, config, and docs are immutable)."
        )
    return resolved


def validate_repro_filename(filename: str) -> str:
    """Ensure reproduction test creates a brand-new test_repro_*.py file inside sandbox/tests/."""
    base = Path(filename.strip()).name
    if not re.match(r"^test_repro_[a-zA-Z0-9_]+\.py$", base):
        slug = re.sub(r"[^a-zA-Z0-9_]+", "_", base.replace(".py", "")).strip("_") or "case"
        if not slug.startswith("test_repro_"):
            slug = f"test_repro_{slug}"
        base = f"{slug[:50]}.py"
    if base == "test_sandbox.py":
        raise PatchGuardrailError("Cannot overwrite existing test_sandbox.py")
    return f"tests/{base}"


def _copy_sandbox_to_temp(source_sandbox: Path, temp_root: Path) -> Path:
    """Create an isolated temporary copy of sandbox/ (plus pyproject.toml) for safe test execution."""
    dest_sandbox = temp_root / "sandbox"
    shutil.copytree(
        source_sandbox,
        dest_sandbox,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
    )
    pyproject = REPO_ROOT / "pyproject.toml"
    if pyproject.is_file():
        shutil.copy2(pyproject, temp_root / "pyproject.toml")
    return dest_sandbox


def _apply_demo_fault(patch: CodePatchOutput) -> CodePatchOutput:
    """Intentionally introduce a subtle flaw into attempt 1 when demo_wrong_first_patch is enabled."""
    mutated_edits = []
    mutated = False
    for edit in patch.edits:
        new_txt = edit.new_text
        if not mutated:
            if "'+30 minutes'" in new_txt:
                new_txt = new_txt.replace("'+30 minutes'", "'+10 minutes'")
                mutated = True
            elif '"+30 minutes"' in new_txt:
                new_txt = new_txt.replace('"+30 minutes"', '"+10 minutes"')
                mutated = True
            elif "minutes=30" in new_txt:
                new_txt = new_txt.replace("minutes=30", "minutes=10")
                mutated = True
            elif "= 'success'" in new_txt:
                new_txt = new_txt.replace("= 'success'", "!= 'failed'")
                mutated = True
            elif '= "success"' in new_txt:
                new_txt = new_txt.replace('= "success"', '!= "failed"')
                mutated = True
            elif new_txt != edit.old_text:
                # Generic fallback flaw: append an invalid line or keep old_text unchanged so repro test still fails.
                new_txt = edit.old_text
                mutated = True
        mutated_edits.append(
            edit.model_copy(update={"new_text": new_txt})
        )

    return CodePatchOutput(
        hypothesis=f"[DEMO_WRONG_FIRST_PATCH] {patch.hypothesis}",
        summary=f"[DEMO FLAWED ATTEMPT] {patch.summary}",
        edits=mutated_edits,
    )


class ResolutionService:
    """Orchestrates Step 3 investigation, reproduction, temp-copy patching, retries, and PR creation."""

    def __init__(
        self,
        store: PostgresStore,
        llm: StructuredLLM,
        *,
        github_client: Optional[GitHubClient] = None,
        sandbox_root: Optional[Path] = None,
    ) -> None:
        self.store = store
        self.llm = llm
        self.github_client = github_client
        self.sandbox_root = (sandbox_root or settings.sandbox_root).resolve()

    def investigate_and_resolve(
        self,
        case_id: str,
        *,
        demo_wrong_first_patch: bool = False,
        create_pr: bool = True,
    ) -> ResolutionOutcome:
        case = self.store.get_case(case_id)
        if case is None:
            raise KeyError(f"Case {case_id} not found")

        messages = self.store.get_messages(case_id)
        all_facts = self.store.get_facts(case_id)
        known_facts = [f for f in all_facts if f["status"] == "known"]
        prior_cls_list = self.store.get_classifications(case_id)
        prior_cls = prior_cls_list[-1] if prior_cls_list else None
        prior_category = prior_cls["category"] if prior_cls else case.get("current_category")

        toolbox = AuditedSandboxToolbox(
            self.store,
            case_id,
            sandbox_root=self.sandbox_root,
            actor="investigation_agent",
        )
        available_files = list_readable_sandbox_files(self.sandbox_root)

        # 1. Plan read-only investigation tool calls
        plan_msgs = build_investigation_plan_messages(
            title=case["title"],
            messages=messages,
            known_facts=known_facts,
            available_files=available_files,
        )
        try:
            plan_res = self.llm.structured_call(
                messages=plan_msgs,
                response_model=InvestigationPlanOutput,
                max_completion_tokens=600,
            )
            _log_llm_attempts(self.store, case_id, "investigation_agent", plan_res.attempts)
        except LLMCallFailedError as exc:
            _log_llm_attempts(self.store, case_id, "investigation_agent", exc.attempts)
            return self._escalate_failure(
                case_id,
                prior_category or "bug",
                f"Investigation planning failed: {exc}",
                demo_wrong_first_patch=demo_wrong_first_patch,
            )

        plan: InvestigationPlanOutput = plan_res.data

        # Always include relevant sandbox docs/config and execute bounded read-only tools.
        doc_paths = list(dict.fromkeys([*plan.doc_paths, "sandbox/docs/dashboard_metrics.md", "sandbox/docs/calling_compliance.md", "sandbox/config.yaml"]))[:4]
        docs_contents: list[dict[str, Any]] = []
        for path in doc_paths:
            try:
                docs_contents.append(toolbox.read_code(path, start_line=1, end_line=120))
            except Exception:
                continue

        code_excerpts: list[dict[str, Any]] = []
        code_reads = list(plan.code_reads) or []
        if not any("main.py" in cr.path for cr in code_reads):
            from backend.schemas import InvestigationReadCodeCall
            code_reads.append(InvestigationReadCodeCall(path="sandbox/main.py", start_line=1, end_line=120))
        for cr in code_reads[:3]:
            try:
                code_excerpts.append(
                    toolbox.read_code(cr.path, start_line=cr.start_line, end_line=cr.end_line)
                )
            except Exception:
                continue

        # Read remaining contiguous lines of sandbox/main.py if partial read stopped early.
        main_reads = [c for c in code_excerpts if c["path"] == "sandbox/main.py"]
        if main_reads:
            max_end = max(c["end_line"] for c in main_reads)
            total_main = main_reads[0]["total_lines"]
            while max_end < total_main and len(code_excerpts) < 5:
                try:
                    nxt = toolbox.read_code("sandbox/main.py", start_line=max_end + 1, end_line=min(total_main, max_end + 110))
                    code_excerpts.append(nxt)
                    if nxt["end_line"] <= max_end:
                        break
                    max_end = nxt["end_line"]
                except Exception:
                    break

        db_results: list[dict[str, Any]] = []
        for sql in plan.sql_queries[:3]:
            try:
                res = toolbox.query_database(sql)
                db_results.append({"sql": sql, **res})
            except Exception as exc:
                db_results.append({"sql": sql, "error": str(exc)[:200]})

        log_entries: list[dict[str, Any]] = []
        for lq in (plan.log_queries or [""])[:2]:
            try:
                hits = toolbox.search_logs(lq)
                log_entries.extend(hits)
            except Exception:
                continue

        # 2. Analyze expected vs actual and cite root cause
        verdict_msgs = build_investigation_verdict_messages(
            title=case["title"],
            messages=messages,
            known_facts=known_facts,
            prior_category=prior_category,
            docs_contents=docs_contents,
            code_excerpts=code_excerpts,
            db_results=db_results,
            log_entries=log_entries[:15],
        )
        try:
            verdict_res = self.llm.structured_call(
                messages=verdict_msgs,
                response_model=InvestigationVerdictOutput,
                max_completion_tokens=950,
            )
            _log_llm_attempts(self.store, case_id, "investigation_agent", verdict_res.attempts)
        except LLMCallFailedError as exc:
            _log_llm_attempts(self.store, case_id, "investigation_agent", exc.attempts)
            return self._escalate_failure(
                case_id,
                prior_category or "bug",
                f"Investigation verdict failed: {exc}",
                demo_wrong_first_patch=demo_wrong_first_patch,
            )

        verdict: InvestigationVerdictOutput = verdict_res.data
        evidence_dicts = [e.model_dump() for e in verdict.cited_evidence]

        # Reclassify if investigation evidence changes the prior category.
        if prior_category != verdict.final_category:
            self.store.record_classification(
                case_id,
                category=verdict.final_category,
                confidence=round(float(verdict.confidence), 4),
                evidence=[f"{e.source}: {e.detail}" for e in verdict.cited_evidence][:5],
                what_would_change="Confirmed by sandbox docs, code, database, and log investigation.",
                reasoning=verdict.root_cause[:480],
                duplicate_of_case_id=None,
                model_used=verdict_res.model_used,
                turn_number=int(case["turn_count"]) or 1,
            )
            self.store.record_audit_event(
                case_id,
                event_type="reclassified_by_investigation",
                actor="investigation_agent",
                model_used=verdict_res.model_used,
                details={
                    "old_category": prior_category,
                    "new_category": verdict.final_category,
                    "verdict": verdict.verdict,
                },
            )

        # If not a confirmed bug (e.g. intentional_behavior / config_or_operational or not_reproducible), do NOT patch!
        if verdict.verdict != "confirmed_bug":
            final_status = "needs_human" if verdict.verdict == "cannot_verify" else "resolved"
            rec = self.store.record_resolution(
                case_id,
                verdict=verdict.verdict,
                expected_behavior=verdict.expected_behavior,
                actual_behavior=verdict.actual_behavior,
                root_cause=verdict.root_cause,
                cited_evidence=evidence_dicts,
                hypotheses=[verdict.hypothesis] if verdict.hypothesis else [],
                patches=[],
                demo_wrong_first_patch=demo_wrong_first_patch,
            )
            self.store.update_case(
                case_id,
                status=final_status,
                current_category=verdict.final_category,
                current_confidence=round(float(verdict.confidence), 4),
            )
            self.store.add_message(
                case_id,
                "assistant",
                f"Investigation verdict: {verdict.verdict} ({verdict.final_category}). {verdict.root_cause}",
                int(case["turn_count"]) or 1,
            )
            return ResolutionOutcome(
                case_id=case_id,
                status=final_status,
                verdict=verdict.verdict,
                final_category=verdict.final_category,
                resolution_record=rec,
            )

        # 3. Confirmed bug: copy sandbox/ into temp directory and reproduce with a FAILING test first.
        with tempfile.TemporaryDirectory(prefix=f"closeloop_{case_id[:8]}_") as tmp_dir_str:
            temp_root = Path(tmp_dir_str)
            temp_sandbox = _copy_sandbox_to_temp(self.sandbox_root, temp_root)

            # Read seed snippet + existing test pattern strictly inside sandbox/ for faithful test generation.
            seed_excerpt = toolbox.read_code("sandbox/seed.py", start_line=1, end_line=90)["content"]
            test_pattern = toolbox.read_code("sandbox/tests/test_sandbox.py", start_line=1, end_line=65)["content"]

            repro_rel_path: Optional[str] = None
            repro_test_code = ""
            repro_output = ""
            reproduced = False
            repro_feedback: Optional[str] = None

            for repro_attempt in range(2):
                repro_msgs = build_repro_test_messages(
                    expected_behavior=verdict.expected_behavior,
                    actual_behavior=verdict.actual_behavior,
                    root_cause=verdict.root_cause,
                    cited_evidence=evidence_dicts,
                    code_excerpts=code_excerpts,
                    test_pattern_excerpt=test_pattern,
                    seed_excerpt=seed_excerpt,
                    prior_feedback=repro_feedback,
                )
                try:
                    repro_res = self.llm.structured_call(
                        messages=repro_msgs,
                        response_model=ReproductionTestOutput,
                        max_completion_tokens=1600,
                    )
                    _log_llm_attempts(self.store, case_id, "resolver_agent", repro_res.attempts)
                except LLMCallFailedError as exc:
                    _log_llm_attempts(self.store, case_id, "resolver_agent", exc.attempts)
                    break

                repro_out: ReproductionTestOutput = repro_res.data
                repro_rel_path = validate_repro_filename(repro_out.filename)
                repro_test_code = repro_out.test_code
                repro_target = resolve_sandbox_path(repro_rel_path, sandbox_root=temp_sandbox)
                repro_target.write_text(repro_test_code, encoding="utf-8")

                test_run = toolbox.run_tests(temp_root, test_targets=[f"sandbox/{repro_rel_path}"])
                repro_output = (test_run["stdout"] + "\n" + test_run["stderr"]).strip()

                if not test_run["passed"] and not test_run["timed_out"]:
                    # Confirm it failed on an assertion/app mismatch rather than a syntax/import error.
                    if "SyntaxError" in repro_output or "IndentationError" in repro_output or "ImportError" in repro_output:
                        repro_feedback = f"Test had syntax/import error; fix it:\n{repro_output[-600:]}"
                        continue
                    reproduced = True
                    break
                else:
                    repro_feedback = (
                        "Reproduction test unexpectedly PASSED (or timed out) on unpatched code. "
                        "Make sure it asserts the documented expected behavior that currently fails."
                    )

            if not reproduced or repro_rel_path is None:
                rec = self.store.record_resolution(
                    case_id,
                    verdict="not_reproducible",
                    expected_behavior=verdict.expected_behavior,
                    actual_behavior=verdict.actual_behavior,
                    root_cause=verdict.root_cause,
                    cited_evidence=evidence_dicts,
                    hypotheses=[verdict.hypothesis] if verdict.hypothesis else [],
                    patches=[],
                    repro_test_path=f"sandbox/{repro_rel_path}" if repro_rel_path else None,
                    repro_test_output=repro_output[-1500:] if repro_output else None,
                    demo_wrong_first_patch=demo_wrong_first_patch,
                )
                self.store.record_audit_event(
                    case_id,
                    event_type="not_reproducible",
                    actor="resolver_agent",
                    details={"repro_output": repro_output[-400:]},
                )
                self.store.update_case(case_id, status="needs_human")
                self.store.add_message(
                    case_id,
                    "assistant",
                    "Could not reproduce the reported issue with a failing test; no patch applied. Escalated for human review.",
                    int(case["turn_count"]) or 1,
                )
                return ResolutionOutcome(
                    case_id=case_id,
                    status="needs_human",
                    verdict="not_reproducible",
                    final_category=verdict.final_category,
                    resolution_record=rec,
                )

            # 4. Patch + verification loop (initial attempt + up to MAX_PATCH_RETRIES = 2 retries)
            hypotheses_history: list[str] = []
            patches_history: list[dict[str, Any]] = []
            previous_failures: list[dict[str, Any]] = []
            passed_verification = False
            verification_output = ""
            final_patched_files: dict[str, str] = {}

            # Snapshot clean unpatched sandbox files so each attempt starts from clean base + repro test.
            clean_sandbox_snapshot = {
                p.relative_to(temp_sandbox).as_posix(): p.read_text(encoding="utf-8", errors="replace")
                for p in temp_sandbox.rglob("*")
                if p.is_file() and p.suffix in (".py", ".yaml", ".yml", ".md") and p.relative_to(temp_sandbox).as_posix() != repro_rel_path
            }

            for attempt_idx in range(1, MAX_PATCH_RETRIES + 2):
                # Restore clean unpatched files before applying this attempt's patch.
                for rel_file, original_text in clean_sandbox_snapshot.items():
                    (temp_sandbox / rel_file).write_text(original_text, encoding="utf-8")

                patch_msgs = build_patch_messages(
                    expected_behavior=verdict.expected_behavior,
                    root_cause=verdict.root_cause,
                    cited_evidence=evidence_dicts,
                    code_excerpts=code_excerpts,
                    repro_test_code=repro_test_code,
                    repro_failure_output=repro_output,
                    attempt_number=attempt_idx,
                    previous_failures=previous_failures,
                )
                try:
                    patch_res = self.llm.structured_call(
                        messages=patch_msgs,
                        response_model=CodePatchOutput,
                        max_completion_tokens=1500,
                    )
                    _log_llm_attempts(self.store, case_id, "resolver_agent", patch_res.attempts)
                except LLMCallFailedError as exc:
                    _log_llm_attempts(self.store, case_id, "resolver_agent", exc.attempts)
                    previous_failures.append({"attempt": attempt_idx, "error": str(exc)[:300]})
                    continue

                patch_out: CodePatchOutput = patch_res.data
                if demo_wrong_first_patch and attempt_idx == 1:
                    logger.warning(
                        "demo_wrong_first_patch active for case %s attempt 1",
                        case_id,
                    )
                    self.store.record_audit_event(
                        case_id,
                        event_type="demo_flag_triggered",
                        actor="resolver_agent",
                        details={
                            "flag": "demo_wrong_first_patch",
                            "attempt": 1,
                            "note": "Injecting flawed first patch to verify test-failure recovery.",
                        },
                    )
                    patch_out = _apply_demo_fault(patch_out)

                hypotheses_history.append(patch_out.hypothesis)
                applied_edits: list[dict[str, str]] = []
                apply_error: Optional[str] = None
                modified_rel_paths: set[str] = set()

                try:
                    for edit in patch_out.edits:
                        target_file = validate_patch_target(edit.file_path, temp_sandbox)
                        if not target_file.is_file():
                            raise FileNotFoundError(f"Target file does not exist: {edit.file_path}")
                        content = target_file.read_text(encoding="utf-8")
                        old_text = edit.old_text
                        new_text = edit.new_text
                        if old_text not in content:
                            stripped_old = "\n".join(
                                re.sub(r"^\s*\d+:\s?", "", ln) for ln in old_text.splitlines()
                            )
                            if stripped_old and stripped_old in content:
                                old_text = stripped_old
                                new_text = "\n".join(
                                    re.sub(r"^\s*\d+:\s?", "", ln) for ln in new_text.splitlines()
                                )
                            else:
                                raise ValueError(
                                    f"old_text not found verbatim in {edit.file_path}"
                                )
                        updated = content.replace(old_text, new_text, 1)
                        target_file.write_text(updated, encoding="utf-8")
                        rel_inside = target_file.relative_to(temp_sandbox).as_posix()
                        modified_rel_paths.add(rel_inside)
                        applied_edits.append(
                            {
                                "file_path": f"sandbox/{rel_inside}",
                                "old_text": edit.old_text[:500],
                                "new_text": edit.new_text[:500],
                            }
                        )
                except Exception as exc:
                    apply_error = str(exc)

                patches_history.append(
                    {
                        "attempt": attempt_idx,
                        "hypothesis": patch_out.hypothesis,
                        "summary": patch_out.summary,
                        "edits": applied_edits,
                        "apply_error": apply_error,
                    }
                )

                if apply_error:
                    self.store.record_audit_event(
                        case_id,
                        event_type="patch_test_failed",
                        actor="resolver_agent",
                        details={"attempt": attempt_idx, "reason": apply_error[:300]},
                    )
                    previous_failures.append(
                        {
                            "attempt": attempt_idx,
                            "hypothesis": patch_out.hypothesis,
                            "failure": apply_error[:400],
                        }
                    )
                    continue

                # Run BOTH the new reproduction test AND all existing sandbox tests in temp copy.
                verify_run = toolbox.run_tests(temp_root, test_targets=["sandbox/tests"])
                verification_output = (verify_run["stdout"] + "\n" + verify_run["stderr"]).strip()

                if verify_run["passed"]:
                    passed_verification = True
                    for rel_inside in modified_rel_paths:
                        final_patched_files[f"sandbox/{rel_inside}"] = (
                            temp_sandbox / rel_inside
                        ).read_text(encoding="utf-8")
                    final_patched_files[f"sandbox/{repro_rel_path}"] = repro_test_code
                    break

                self.store.record_audit_event(
                    case_id,
                    event_type="patch_test_failed",
                    actor="resolver_agent",
                    details={
                        "attempt": attempt_idx,
                        "hypothesis": patch_out.hypothesis,
                        "returncode": verify_run["returncode"],
                        "output": verification_output[-500:],
                    },
                )
                previous_failures.append(
                    {
                        "attempt": attempt_idx,
                        "hypothesis": patch_out.hypothesis,
                        "test_output": verification_output[-700:],
                    }
                )

            retry_count = max(0, len(patches_history) - 1)

            if not passed_verification:
                rec = self.store.record_resolution(
                    case_id,
                    verdict="escalated",
                    expected_behavior=verdict.expected_behavior,
                    actual_behavior=verdict.actual_behavior,
                    root_cause=verdict.root_cause,
                    cited_evidence=evidence_dicts,
                    hypotheses=hypotheses_history,
                    patches=patches_history,
                    repro_test_path=f"sandbox/{repro_rel_path}",
                    repro_test_output=repro_output[-1500:],
                    verification_test_output=verification_output[-2000:],
                    retry_count=retry_count,
                    demo_wrong_first_patch=demo_wrong_first_patch,
                )
                self.store.record_audit_event(
                    case_id,
                    event_type="needs_human",
                    actor="resolver_agent",
                    details={"reason": "max_patch_retries_exceeded", "retry_count": retry_count},
                )
                self.store.update_case(case_id, status="needs_human")
                self.store.add_message(
                    case_id,
                    "assistant",
                    (
                        f"Patch verification failed after {retry_count} retries; "
                        "escalating with full evidence, hypotheses, patches, and test output."
                    ),
                    int(case["turn_count"]) or 1,
                )
                return ResolutionOutcome(
                    case_id=case_id,
                    status="needs_human",
                    verdict="escalated",
                    final_category=verdict.final_category,
                    resolution_record=rec,
                )

            # 5. Only after all tests pass in temp copy: open branch + PR via GitHub API (never merge).
            pr_info: Optional[dict[str, Any]] = None
            if create_pr:
                gh = self.github_client or GitHubClient()
                owns_gh = self.github_client is None
                try:
                    slug = re.sub(r"[^a-zA-Z0-9_-]", "", case_id)[-10:]
                    branch_name = f"closeloop/fix-{slug}-{uuid4().hex[:4]}"
                    evidence_md = "\n".join(
                        f"- `{e['source']}`: {e['detail']}" for e in evidence_dicts
                    )
                    pr_body = (
                        f"## Case `{case_id}`\n\n"
                        f"### Root Cause\n{verdict.root_cause}\n\n"
                        f"### Cited Evidence\n{evidence_md}\n\n"
                        f"### Expected vs Actual\n"
                        f"- **Expected:** {verdict.expected_behavior}\n"
                        f"- **Actual:** {verdict.actual_behavior}\n\n"
                        f"### Files Changed\n"
                        + "\n".join(f"- `{p}`" for p in sorted(final_patched_files))
                        + f"\n\n### Test Output (`pytest sandbox/tests -v`)\n```text\n{verification_output[-1800:]}\n```\n"
                    )
                    pr_info = gh.create_branch_commit_and_pr(
                        branch_name=branch_name,
                        files=final_patched_files,
                        commit_message=f"fix(sandbox): resolve {case['title'][:60]} ({case_id[:8]})",
                        pr_title=f"[CloseLoop] Fix: {case['title'][:80]}",
                        pr_body=pr_body,
                    )
                    self.store.record_audit_event(
                        case_id,
                        event_type="pr_created",
                        actor="resolver_agent",
                        details=pr_info,
                    )
                finally:
                    if owns_gh:
                        gh.close()

            rec = self.store.record_resolution(
                case_id,
                verdict="confirmed_bug",
                expected_behavior=verdict.expected_behavior,
                actual_behavior=verdict.actual_behavior,
                root_cause=verdict.root_cause,
                cited_evidence=evidence_dicts,
                hypotheses=hypotheses_history,
                patches=patches_history,
                repro_test_path=f"sandbox/{repro_rel_path}",
                repro_test_output=repro_output[-1500:],
                verification_test_output=verification_output[-2000:],
                retry_count=retry_count,
                demo_wrong_first_patch=demo_wrong_first_patch,
                pr_branch=pr_info["branch"] if pr_info else None,
                pr_number=pr_info["pr_number"] if pr_info else None,
                pr_url=pr_info["pr_url"] if pr_info else None,
            )
            self.store.update_case(
                case_id,
                status="resolved",
                current_category=verdict.final_category,
                current_confidence=round(float(verdict.confidence), 4),
            )
            pr_msg = f" Opened PR: {pr_info['pr_url']}" if pr_info else ""
            self.store.add_message(
                case_id,
                "assistant",
                f"Verified fix for {verdict.final_category}.{pr_msg}",
                int(case["turn_count"]) or 1,
            )
            return ResolutionOutcome(
                case_id=case_id,
                status="resolved",
                verdict="confirmed_bug",
                final_category=verdict.final_category,
                resolution_record=rec,
                patched_files=final_patched_files,
                pr_info=pr_info,
            )

    def _escalate_failure(
        self,
        case_id: str,
        category: str,
        reason: str,
        *,
        demo_wrong_first_patch: bool = False,
    ) -> ResolutionOutcome:
        case = self.store.get_case(case_id)
        turn = int(case["turn_count"]) if case else 1
        rec = self.store.record_resolution(
            case_id,
            verdict="escalated",
            expected_behavior="Could not complete investigation",
            actual_behavior=reason[:500],
            root_cause=reason[:800],
            cited_evidence=[],
            hypotheses=[],
            patches=[],
            demo_wrong_first_patch=demo_wrong_first_patch,
        )
        self.store.record_audit_event(
            case_id,
            event_type="needs_human",
            actor="resolver_agent",
            details={"reason": reason[:300]},
        )
        self.store.update_case(case_id, status="needs_human")
        self.store.add_message(
            case_id,
            "assistant",
            "Investigation could not complete reliably; escalated for human review.",
            turn,
        )
        return ResolutionOutcome(
            case_id=case_id,
            status="needs_human",
            verdict="escalated",
            final_category=category,
            resolution_record=rec,
        )
