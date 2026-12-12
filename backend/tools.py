"""Read-only tools for searching sandbox docs/config and similar cases in Postgres."""

from pathlib import Path
import re
from typing import Any, Optional

from backend.config import settings
from backend.db import PostgresStore


class SandboxPathViolationError(PermissionError):
    """Raised when a file access or search attempts to escape sandbox/."""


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
