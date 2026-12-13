"""Read-only tools for searching sandbox docs/config and similar cases in Postgres."""

import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from typing import Any, Optional

from backend.config import settings
from backend.db import PostgresStore


class SandboxPathViolationError(PermissionError):
    """Raised when a file access or search attempts to escape sandbox/."""


class SqlPermissionError(PermissionError):
    """Raised when a database query violates read-only SELECT-only policy."""


_ALLOWED_EXTENSIONS = frozenset({".md", ".yaml", ".yml", ".py", ".txt"})
_IGNORED_DIRS = frozenset({"__pycache__", ".pytest_cache", "data", "logs", "tests"})
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "are",
        "was",
        "were",
        "have",
        "has",
        "not",
        "but",
        "when",
        "what",
        "why",
        "how",
        "can",
        "you",
        "our",
        "all",
        "into",
        "about",
        "being",
        "their",
        "they",
        "them",
        "getting",
    }
)


def _sandbox_root(override: Optional[Path] = None) -> Path:
    return (override or settings.sandbox_root).resolve()


def resolve_sandbox_path(relative_path: str, sandbox_root: Optional[Path] = None) -> Path:
    """Resolve a path strictly within sandbox/, blocking traversal and external paths."""
    if not relative_path or "\x00" in relative_path:
        raise SandboxPathViolationError("Empty or null-byte path is not allowed.")

    normalized = relative_path.replace("\\", "/").strip()
    if normalized.startswith("/") or normalized.startswith("~"):
        raise SandboxPathViolationError(f"Absolute or home path rejected: {relative_path}")
    if len(normalized) >= 2 and normalized[1] == ":":
        raise SandboxPathViolationError(f"Drive-qualified path rejected: {relative_path}")
    if normalized == "sandbox":
        normalized = "."
    elif normalized.startswith("sandbox/"):
        normalized = normalized[len("sandbox/") :]

    root = _sandbox_root(sandbox_root)
    candidate = (root / normalized).resolve(strict=False)
    if candidate != root and not candidate.is_relative_to(root):
        raise SandboxPathViolationError(
            f"Access outside sandbox/ is forbidden: {relative_path}"
        )
    return candidate


def read_sandbox_file(
    relative_path: str,
    *,
    sandbox_root: Optional[Path] = None,
    max_chars: int = 1200,
) -> str:
    """Read a text file strictly inside sandbox/, returning bounded content."""
    target = resolve_sandbox_path(relative_path, sandbox_root=sandbox_root)
    if not target.is_file():
        raise FileNotFoundError(f"Sandbox file not found: {relative_path}")
    content = target.read_text(encoding="utf-8", errors="replace")
    if len(content) > max_chars:
        return content[:max_chars] + "\n...[truncated]"
    return content


def _extract_keywords(query: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9_]+", (query or "").lower())
    return [t for t in tokens if len(t) >= 2 and t not in _STOPWORDS]


def _best_snippet(text: str, keywords: list[str], max_chars: int) -> str:
    if len(text) <= max_chars:
        return text.strip()
    lower = text.lower()
    best_pos = 0
    for kw in keywords:
        idx = lower.find(kw)
        if idx != -1:
            best_pos = max(0, idx - 80)
            break
    snippet = text[best_pos : best_pos + max_chars].strip()
    if best_pos > 0:
        snippet = "..." + snippet
    if best_pos + max_chars < len(text):
        snippet = snippet + "..."
    return snippet


def search_docs(
    query: str,
    *,
    subpath: Optional[str] = None,
    sandbox_root: Optional[Path] = None,
    max_results: int = 4,
    max_chars_per_result: int = 450,
) -> list[dict[str, Any]]:
    """Search documentation, config, and code strictly inside sandbox/."""
    root = _sandbox_root(sandbox_root)
    search_base = resolve_sandbox_path(subpath, sandbox_root=root) if subpath else root
    if not search_base.exists():
        return []

    files: list[Path] = []
    if search_base.is_file():
        files = [search_base]
    else:
        for path in sorted(search_base.rglob("*")):
            if not path.is_file():
                continue
            resolved = path.resolve()
            if not resolved.is_relative_to(root):
                continue
            if any(part in _IGNORED_DIRS for part in resolved.relative_to(root).parts):
                continue
            if resolved.suffix.lower() not in _ALLOWED_EXTENSIONS:
                continue
            files.append(resolved)

    keywords = _extract_keywords(query)
    scored: list[tuple[float, Path, str]] = []

    for file_path in files:
        rel = file_path.relative_to(root).as_posix()
        text = file_path.read_text(encoding="utf-8", errors="replace")
        lower_text = text.lower()
        lower_rel = rel.lower()

        hits = 0.0
        for kw in keywords:
            count = lower_text.count(kw)
            if count > 0:
                hits += min(5, count)
            if kw in lower_rel:
                hits += 2.0

        if hits <= 0 and keywords:
            continue

        # Prioritize docs and config files over implementation code.
        if rel.startswith("docs/") or rel == "config.yaml":
            hits += 1.5

        scored.append((hits, file_path, _best_snippet(text, keywords, max_chars_per_result)))

    scored.sort(key=lambda item: (-item[0], item[1].as_posix()))

    return [
        {
            "path": f"sandbox/{path.relative_to(root).as_posix()}",
            "score": round(score, 2),
            "snippet": snippet,
        }
        for score, path, snippet in scored[:max_results]
    ]


def find_similar_cases(
    store: PostgresStore,
    query: str,
    *,
    exclude_case_id: Optional[str] = None,
    limit: int = 4,
) -> list[dict[str, Any]]:
    """Search prior cases via Postgres full-text search with bounded output."""
    rows = store.search_similar_cases_fts(
        query,
        exclude_case_id=exclude_case_id,
        limit=limit,
    )
    return [
        {
            "case_id": row["case_id"],
            "title": row["title"],
            "status": row["status"],
            "category": row["current_category"],
            "confidence": row["current_confidence"],
            "snippet": (row.get("snippet") or "")[:200],
            "rank": round(float(row.get("rank") or 0.0), 4),
        }
        for row in rows
    ]



_FORBIDDEN_SQL_KEYWORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|pragma|attach|detach|vacuum|reindex|truncate|grant|revoke)\b",
    re.IGNORECASE,
)


def _validate_select_only_sql(sql: str) -> str:
    """Validate that SQL is a single read-only SELECT (or WITH ... SELECT) statement."""
    cleaned = re.sub(r"--[^\n]*", " ", sql or "")
    cleaned = re.sub(r"/\*.*?\*/", " ", cleaned, flags=re.DOTALL).strip()
    if not cleaned:
        raise SqlPermissionError("SQL query must not be empty.")

    stripped = cleaned.rstrip(";").strip()
    if ";" in stripped:
        raise SqlPermissionError("Multiple SQL statements are not permitted.")

    lowered = stripped.lower()
    if not (lowered.startswith("select ") or lowered.startswith("with ")):
        raise SqlPermissionError("Only SELECT queries are permitted.")

    if _FORBIDDEN_SQL_KEYWORDS.search(stripped):
        raise SqlPermissionError("Write, DDL, PRAGMA, or ATTACH SQL keywords are forbidden.")
    return stripped


def read_code(
    relative_path: str,
    *,
    start_line: int = 1,
    end_line: int = 120,
    sandbox_root: Optional[Path] = None,
    max_chars: int = 5500,
) -> dict[str, Any]:
    """Read numbered lines from a file strictly inside sandbox/."""
    target = resolve_sandbox_path(relative_path, sandbox_root=sandbox_root)
    if not target.is_file():
        raise FileNotFoundError(f"Sandbox file not found: {relative_path}")

    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(1, start_line)
    requested_end = min(len(lines), max(start, min(end_line, start + 119)))

    included: list[str] = []
    actual_end = start - 1
    char_count = 0
    for idx in range(start, requested_end + 1):
        formatted = f"{idx}: {lines[idx - 1]}"
        add_len = len(formatted) + (1 if included else 0)
        if included and char_count + add_len > max_chars:
            break
        included.append(formatted)
        char_count += add_len
        actual_end = idx

    excerpt = "\n".join(included)
    if actual_end < requested_end:
        excerpt += "\n...[truncated]"

    root = _sandbox_root(sandbox_root)
    return {
        "path": f"sandbox/{target.relative_to(root).as_posix()}",
        "start_line": start,
        "end_line": max(start, actual_end),
        "total_lines": len(lines),
        "content": excerpt,
    }


def search_logs(
    query: str = "",
    *,
    log_rel_path: str = "logs/collections.log",
    sandbox_root: Optional[Path] = None,
    max_lines: int = 15,
    max_chars_per_line: int = 240,
) -> list[dict[str, Any]]:
    """Search structured sandbox log lines strictly within sandbox/."""
    target = resolve_sandbox_path(log_rel_path, sandbox_root=sandbox_root)
    if not target.is_file():
        return []

    keywords = _extract_keywords(query)
    raw_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    matches: list[dict[str, Any]] = []
    for line_no, line in enumerate(raw_lines, start=1):
        if not line.strip():
            continue
        lower = line.lower()
        if keywords and not any(kw in lower for kw in keywords):
            continue
        snippet = line if len(line) <= max_chars_per_line else line[:max_chars_per_line] + "..."
        matches.append({"line": line_no, "entry": snippet})

    if not matches and raw_lines:
        # Return most recent log entries if keyword query yielded no exact hit.
        for offset, line in enumerate(raw_lines[-max_lines:]):
            line_no = len(raw_lines) - min(len(raw_lines), max_lines) + offset + 1
            snippet = line if len(line) <= max_chars_per_line else line[:max_chars_per_line] + "..."
            matches.append({"line": line_no, "entry": snippet})

    return matches[-max_lines:]


def query_database(
    sql: str,
    *,
    db_rel_path: str = "data/collections.db",
    sandbox_root: Optional[Path] = None,
    max_rows: int = 25,
) -> dict[str, Any]:
    """Execute a read-only SELECT query against the sandbox SQLite database."""
    safe_sql = _validate_select_only_sql(sql)
    target_db = resolve_sandbox_path(db_rel_path, sandbox_root=sandbox_root)
    if not target_db.is_file():
        raise FileNotFoundError(f"Sandbox database not found: {db_rel_path}")

    uri = f"file:{target_db.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.execute(safe_sql)
        rows = [dict(row) for row in cursor.fetchmany(max_rows)]
        return {
            "row_count": len(rows),
            "truncated": cursor.fetchone() is not None,
            "rows": rows,
        }
    finally:
        conn.close()


def stripped_test_env(work_root: Path) -> dict[str, str]:
    """Build a minimal subprocess environment stripped of all API/DB/GitHub secrets."""
    allowed_keys = (
        "PATH",
        "SYSTEMROOT",
        "PATHEXT",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "HOME",
        "USERPROFILE",
    )
    env: dict[str, str] = {}
    for key in allowed_keys:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(work_root.resolve())
    return env


def run_tests(
    work_root: Path,
    *,
    test_targets: Optional[list[str]] = None,
    timeout_seconds: Optional[int] = None,
) -> dict[str, Any]:
    """Run pytest inside a temporary workspace copy with timeout and secret-stripped env."""
    sandbox_copy = (work_root / "sandbox").resolve()
    if not sandbox_copy.is_dir():
        raise SandboxPathViolationError("Temporary workspace does not contain a sandbox/ directory.")

    targets = test_targets or ["sandbox/tests"]
    resolved_targets: list[str] = []
    for raw_target in targets:
        if "evals" in raw_target.replace("\\", "/").lower():
            raise SandboxPathViolationError(f"evals/ is forbidden in run_tests: {raw_target}")
        resolved = resolve_sandbox_path(raw_target, sandbox_root=sandbox_copy)
        rel = f"sandbox/{resolved.relative_to(sandbox_copy).as_posix()}"
        resolved_targets.append(rel)

    timeout = timeout_seconds if timeout_seconds is not None else settings.test_timeout_seconds
    cmd = [sys.executable, "-m", "pytest", *resolved_targets, "-v", "--tb=short"]

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(work_root),
            env=stripped_test_env(work_root),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        stdout = (proc.stdout or "")[-2200:]
        stderr = (proc.stderr or "")[-1000:]
        return {
            "passed": proc.returncode == 0,
            "returncode": proc.returncode,
            "timed_out": False,
            "stdout": stdout,
            "stderr": stderr,
        }
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return {
            "passed": False,
            "returncode": -1,
            "timed_out": True,
            "stdout": out[-1500:],
            "stderr": (err + f"\nTimed out after {timeout}s")[-1000:],
        }


class AuditedSandboxToolbox:
    """Permission-checked and audit-logged facade for Step 3 sandbox investigation tools."""

    def __init__(
        self,
        store: PostgresStore,
        case_id: str,
        *,
        sandbox_root: Optional[Path] = None,
        actor: str = "investigation_agent",
    ) -> None:
        self.store = store
        self.case_id = case_id
        self.sandbox_root = sandbox_root
        self.actor = actor

    def _audit(self, tool: str, args: dict[str, Any], allowed: bool, summary: dict[str, Any]) -> None:
        self.store.record_audit_event(
            self.case_id,
            event_type="tool_call",
            actor=self.actor,
            details={"tool": tool, "allowed": allowed, "args": args, **summary},
        )

    def read_code(self, relative_path: str, start_line: int = 1, end_line: int = 120) -> dict[str, Any]:
        args = {"path": relative_path, "start_line": start_line, "end_line": end_line}
        try:
            res = read_code(
                relative_path,
                start_line=start_line,
                end_line=end_line,
                sandbox_root=self.sandbox_root,
            )
            self._audit("read_code", args, True, {"total_lines": res["total_lines"]})
            return res
        except Exception as exc:
            self._audit("read_code", args, False, {"error": str(exc)[:200]})
            raise

    def search_logs(self, query: str = "") -> list[dict[str, Any]]:
        args = {"query": query[:120]}
        try:
            res = search_logs(query, sandbox_root=self.sandbox_root)
            self._audit("search_logs", args, True, {"hits": len(res)})
            return res
        except Exception as exc:
            self._audit("search_logs", args, False, {"error": str(exc)[:200]})
            raise

    def query_database(self, sql: str) -> dict[str, Any]:
        args = {"sql": sql[:240]}
        try:
            res = query_database(sql, sandbox_root=self.sandbox_root)
            self._audit("query_database", args, True, {"row_count": res["row_count"]})
            return res
        except Exception as exc:
            self._audit("query_database", args, False, {"error": str(exc)[:200]})
            raise

    def run_tests(
        self,
        work_root: Path,
        test_targets: Optional[list[str]] = None,
        timeout_seconds: Optional[int] = None,
    ) -> dict[str, Any]:
        args = {"targets": test_targets or ["sandbox/tests"], "work_root": str(work_root)}
        try:
            res = run_tests(
                work_root,
                test_targets=test_targets,
                timeout_seconds=timeout_seconds,
            )
            self._audit(
                "run_tests",
                args,
                True,
                {"passed": res["passed"], "returncode": res["returncode"], "timed_out": res["timed_out"]},
            )
            return res
        except Exception as exc:
            self._audit("run_tests", args, False, {"error": str(exc)[:200]})
            raise
