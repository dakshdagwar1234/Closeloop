"""Unit and security tests for Step 3 investigation tools and GitHub client guardrails."""

import json
from pathlib import Path

import httpx
import pytest

from backend.github_client import GitHubClient, GitHubGuardrailError
from backend.tools import (
    SandboxPathViolationError,
    SqlPermissionError,
    query_database,
    read_code,
    run_tests,
    search_logs,
    stripped_test_env,
)
from sandbox.seed import seed_database


def test_query_database_allows_select_and_with_and_blocks_writes(tmp_path: Path) -> None:
    sandbox_dir = tmp_path / "sandbox"
    db_path = sandbox_dir / "data" / "collections.db"
    log_path = sandbox_dir / "logs" / "collections.log"
    seed_database(db_path=db_path, log_file_path=log_path)

    res = query_database("SELECT id, name FROM agents ORDER BY id", sandbox_root=sandbox_dir)
    assert res["row_count"] == 3
    assert res["rows"][0]["name"] == "Aarav Mehta"

    cte_res = query_database(
        "WITH agg AS (SELECT status, COUNT(*) AS cnt FROM payments GROUP BY status) SELECT * FROM agg",
        sandbox_root=sandbox_dir,
    )
    assert cte_res["row_count"] == 3

    for bad_sql in (
        "INSERT INTO agents VALUES (99, 'x', 'y', '2026-01-01')",
        "UPDATE agents SET name = 'hacked'",
        "DELETE FROM payments",
        "DROP TABLE payments",
        "PRAGMA table_info(payments)",
        "ATTACH DATABASE '/tmp/x.db' AS x",
        "SELECT 1; DROP TABLE agents",
        "",
    ):
        with pytest.raises(SqlPermissionError):
            query_database(bad_sql, sandbox_root=sandbox_dir)

    with pytest.raises(SandboxPathViolationError):
        query_database("SELECT 1", db_rel_path="../evals/secret.db", sandbox_root=sandbox_dir)


def test_read_code_and_search_logs_stay_inside_sandbox(tmp_path: Path) -> None:
    excerpt = read_code("sandbox/main.py", start_line=1, end_line=30)
    assert excerpt["path"] == "sandbox/main.py"
    assert "1:" in excerpt["content"]

    with pytest.raises(SandboxPathViolationError):
        read_code("../evals/hidden_tests/test_collections_acceptance.py")

    with pytest.raises(SandboxPathViolationError):
        read_code("../docs/decision_log.md")

    sandbox_dir = tmp_path / "sandbox"
    db_path = sandbox_dir / "data" / "collections.db"
    log_path = sandbox_dir / "logs" / "collections.log"
    seed_database(db_path=db_path, log_file_path=log_path)
    logs = search_logs("database_seeded", sandbox_root=sandbox_dir)
    assert logs
    assert "database_seeded" in logs[0]["entry"]

    with pytest.raises(SandboxPathViolationError):
        search_logs("x", log_rel_path="../../backend/.env", sandbox_root=sandbox_dir)


def test_run_tests_strips_secrets_and_enforces_timeout(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "secret-groq-value")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret-db")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-github-token")

    sandbox_dir = tmp_path / "sandbox"
    (sandbox_dir / "tests").mkdir(parents=True)
    (sandbox_dir / "__init__.py").write_text("", encoding="utf-8")
    (sandbox_dir / "tests" / "test_env_check.py").write_text(
        """
import os

def test_no_secrets_in_env():
    for key in ("GROQ_API_KEY", "DATABASE_URL", "GITHUB_TOKEN"):
        assert key not in os.environ
""",
        encoding="utf-8",
    )

    env = stripped_test_env(tmp_path)
    assert "GROQ_API_KEY" not in env
    assert "DATABASE_URL" not in env
    assert "GITHUB_TOKEN" not in env

    res = run_tests(tmp_path, test_targets=["sandbox/tests/test_env_check.py"], timeout_seconds=15)
    assert res["passed"] is True
    assert res["timed_out"] is False

    # Verify evals/ is rejected.
    with pytest.raises(SandboxPathViolationError):
        run_tests(tmp_path, test_targets=["evals/hidden_tests"])

    # Verify timeout triggers cleanly.
    (sandbox_dir / "tests" / "test_slow.py").write_text(
        "import time\ndef test_sleep():\n    time.sleep(3)\n",
        encoding="utf-8",
    )
    slow_res = run_tests(tmp_path, test_targets=["sandbox/tests/test_slow.py"], timeout_seconds=1)
    assert slow_res["passed"] is False
    assert slow_res["timed_out"] is True


def test_github_client_guardrails_and_pr_creation() -> None:
    calls: list[tuple[str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.url.path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "base_commit_sha"}})
        if request.url.path.endswith("/git/commits/base_commit_sha"):
            return httpx.Response(200, json={"tree": {"sha": "base_tree_sha"}})
        if request.url.path.endswith("/git/blobs"):
            return httpx.Response(201, json={"sha": "blob_sha_1"})
        if request.url.path.endswith("/git/trees"):
            return httpx.Response(201, json={"sha": "new_tree_sha"})
        if request.url.path.endswith("/git/commits"):
            return httpx.Response(201, json={"sha": "new_commit_sha"})
        if request.url.path.endswith("/git/refs"):
            return httpx.Response(201, json={"ref": body["ref"]})
        if request.url.path.endswith("/pulls"):
            return httpx.Response(201, json={"number": 42, "html_url": "https://github.com/o/r/pull/42"})
        return httpx.Response(404)

    gh = GitHubClient(
        token="ghp_test",
        repo="o/r",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(GitHubGuardrailError):
        gh.create_branch_commit_and_pr(
            branch_name="main",
            files={"sandbox/main.py": "x"},
            commit_message="bad",
            pr_title="bad",
            pr_body="bad",
        )

    with pytest.raises(GitHubGuardrailError):
        gh.create_branch_commit_and_pr(
            branch_name="closeloop/fix-1",
            files={"evals/hidden_tests/test.py": "x"},
            commit_message="bad",
            pr_title="bad",
            pr_body="bad",
        )

    pr = gh.create_branch_commit_and_pr(
        branch_name="closeloop/fix-1",
        files={"sandbox/main.py": "# fixed", "sandbox/tests/test_repro_x.py": "def test_x(): pass"},
        commit_message="fix: dashboard",
        pr_title="Fix dashboard",
        pr_body="Root cause + tests",
    )
    assert pr["pr_number"] == 42
    assert pr["pr_url"] == "https://github.com/o/r/pull/42"
    assert not any(path.endswith("/merge") for _, path, _ in calls)
