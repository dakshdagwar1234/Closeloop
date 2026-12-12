"""Unit and security tests for sandbox-restricted read-only tools."""

from pathlib import Path

import pytest

from backend.tools import (
    SandboxPathViolationError,
    read_sandbox_file,
    resolve_sandbox_path,
    search_docs,
)


def test_search_docs_finds_calling_compliance_and_truncates() -> None:
    results = search_docs("calling window 19:00 08:00 IST blocked", max_results=3, max_chars_per_result=180)
    assert results
    paths = [r["path"] for r in results]
    assert any("calling_compliance.md" in p or "config.yaml" in p for p in paths)
    for item in results:
        assert item["path"].startswith("sandbox/")
        assert len(item["snippet"]) <= 186


@pytest.mark.parametrize(
    "bad_path",
    [
        "../evals/hidden_tests/test_collections_acceptance.py",
        "../docs/decision_log.md",
        "docs/../../evals/hidden_tests/test_collections_acceptance.py",
        "docs/../../docs/decision_log.md",
        "../../backend/.env",
        "/etc/passwd",
        "C:\\Windows\\System32\\drivers\\etc\\hosts",
        "~/secret.txt",
        "docs/foo\x00bar.md",
        "",
    ],
)
def test_path_traversal_blocked_everywhere(bad_path: str) -> None:
    with pytest.raises(SandboxPathViolationError):
        resolve_sandbox_path(bad_path)

    with pytest.raises(SandboxPathViolationError):
        read_sandbox_file(bad_path)

    if bad_path:
        with pytest.raises(SandboxPathViolationError):
            search_docs("test", subpath=bad_path)


def test_evals_and_root_docs_unreachable_via_search_docs() -> None:
    # Even a query for hidden test filenames must only return files inside sandbox/.
    results = search_docs("test_collections_acceptance decision_log", max_results=10)
    for r in results:
        assert r["path"].startswith("sandbox/")
        assert "evals/" not in r["path"]
        assert not r["path"].startswith("docs/")


def test_symlink_escape_outside_sandbox_is_blocked(tmp_path: Path) -> None:
    sandbox_dir = tmp_path / "sandbox"
    outside_dir = tmp_path / "evals"
    sandbox_dir.mkdir()
    outside_dir.mkdir()
    secret_file = outside_dir / "hidden.txt"
    secret_file.write_text("secret", encoding="utf-8")

    link_path = sandbox_dir / "escape_link.txt"
    try:
        link_path.symlink_to(secret_file)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this Windows host")

    with pytest.raises(SandboxPathViolationError):
        read_sandbox_file("escape_link.txt", sandbox_root=sandbox_dir)
