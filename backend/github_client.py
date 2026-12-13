"""GitHub REST API client for creating branches and pull requests (never pushing to main or merging)."""

from typing import Any, Optional

import httpx

from backend.config import settings


class GitHubGuardrailError(PermissionError):
    """Raised when an operation attempts to write to main/master or merge."""


class GitHubClient:
    """Minimal GitHub REST client for atomic branch commits and pull request creation."""

    def __init__(
        self,
        *,
        token: Optional[str] = None,
        repo: Optional[str] = None,
        base_url: str = "https://api.github.com",
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self.token = (token if token is not None else settings.github_token).strip()
        self.repo = (repo or settings.github_repo).strip()
        self.base_url = base_url.rstrip("/")
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=30.0)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _headers(self) -> dict[str, str]:
        if not self.token:
            raise RuntimeError("GITHUB_TOKEN is not configured.")
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    @staticmethod
    def validate_branch_name(branch_name: str) -> str:
        cleaned = (branch_name or "").strip()
        if not cleaned or cleaned in ("main", "master", "refs/heads/main", "refs/heads/master"):
            raise GitHubGuardrailError(f"Refusing to push or target protected branch: {branch_name}")
        if cleaned.startswith("refs/heads/"):
            cleaned = cleaned[len("refs/heads/") :]
        if cleaned in ("main", "master"):
            raise GitHubGuardrailError(f"Refusing to push to protected branch: {cleaned}")
        return cleaned

    @staticmethod
    def validate_repo_paths(files: dict[str, str]) -> None:
        for path in files:
            norm = path.replace("\\", "/").strip()
            if not norm.startswith("sandbox/") or ".." in norm.split("/"):
                raise GitHubGuardrailError(f"PR files must stay inside sandbox/: {path}")

    def create_branch_commit_and_pr(
        self,
        *,
        branch_name: str,
        files: dict[str, str],
        commit_message: str,
        pr_title: str,
        pr_body: str,
        base_branch: str = "main",
    ) -> dict[str, Any]:
        """Create a new branch from main, commit files atomically, and open a PR without merging."""
        safe_branch = self.validate_branch_name(branch_name)
        self.validate_repo_paths(files)
        if not files:
            raise ValueError("files must not be empty when creating a PR.")

        headers = self._headers()
        repo_api = f"{self.base_url}/repos/{self.repo}"

        # 1. Get base branch head commit SHA
        ref_resp = self._client.get(f"{repo_api}/git/ref/heads/{base_branch}", headers=headers)
        ref_resp.raise_for_status()
        base_sha = ref_resp.json()["object"]["sha"]

        # 2. Get base commit's tree SHA
        commit_resp = self._client.get(f"{repo_api}/git/commits/{base_sha}", headers=headers)
        commit_resp.raise_for_status()
        base_tree_sha = commit_resp.json()["tree"]["sha"]

        # 3. Create blobs for each modified/added sandbox file
        tree_entries: list[dict[str, str]] = []
        for repo_path, content in sorted(files.items()):
            blob_resp = self._client.post(
                f"{repo_api}/git/blobs",
                headers=headers,
                json={"content": content, "encoding": "utf-8"},
            )
            blob_resp.raise_for_status()
            tree_entries.append(
                {
                    "path": repo_path.replace("\\", "/"),
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob_resp.json()["sha"],
                }
            )

        # 4. Create new tree & commit
        tree_resp = self._client.post(
            f"{repo_api}/git/trees",
            headers=headers,
            json={"base_tree": base_tree_sha, "tree": tree_entries},
        )
        tree_resp.raise_for_status()
        new_tree_sha = tree_resp.json()["sha"]

        new_commit_resp = self._client.post(
            f"{repo_api}/git/commits",
            headers=headers,
            json={
                "message": commit_message,
                "tree": new_tree_sha,
                "parents": [base_sha],
            },
        )
        new_commit_resp.raise_for_status()
        new_commit_sha = new_commit_resp.json()["sha"]

        # 5. Create branch ref (never main/master)
        create_ref_resp = self._client.post(
            f"{repo_api}/git/refs",
            headers=headers,
            json={"ref": f"refs/heads/{safe_branch}", "sha": new_commit_sha},
        )
        create_ref_resp.raise_for_status()

        # 6. Open PR (never merge)
        pr_resp = self._client.post(
            f"{repo_api}/pulls",
            headers=headers,
            json={
                "title": pr_title[:240],
                "head": safe_branch,
                "base": base_branch,
                "body": pr_body,
            },
        )
        pr_resp.raise_for_status()
        pr_data = pr_resp.json()

        return {
            "branch": safe_branch,
            "commit_sha": new_commit_sha,
            "pr_number": pr_data["number"],
            "pr_url": pr_data["html_url"],
        }
