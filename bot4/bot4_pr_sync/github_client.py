"""GitHub REST helpers for Bot4 PR sync."""

from __future__ import annotations

import time
from typing import Any, Callable, Optional, Union

import httpx

from shared.utils.sha import normalize_sha

TokenProvider = Callable[[], str]


class GitHubSyncClient:
    def __init__(self, token: Union[str, TokenProvider], *, timeout: float = 60.0) -> None:
        if callable(token):
            self._token_provider: TokenProvider = token
        else:
            static = str(token)
            self._token_provider = lambda: static
        self._http = httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            event_hooks={"request": [self._inject_auth]},
        )

    def _inject_auth(self, request: httpx.Request) -> None:
        request.headers["Authorization"] = f"Bearer {self._token_provider()}"

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitHubSyncClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    @staticmethod
    def split_repo(full_name: str) -> tuple[str, str]:
        if "/" not in full_name:
            raise ValueError(f"invalid github_repo: {full_name}")
        owner, repo = full_name.split("/", 1)
        return owner, repo

    @staticmethod
    def http_error_detail(exc: httpx.HTTPStatusError) -> str:
        response = exc.response
        if response is None:
            return str(exc)
        try:
            payload = response.json()
        except ValueError:
            return (response.text or str(exc)).strip()
        message = payload.get("message") or str(exc)
        errors = payload.get("errors")
        if errors:
            return f"{message}; errors={errors}"
        return str(message)

    def get_repo(self, github_repo: str) -> dict[str, Any]:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}")
        response.raise_for_status()
        return response.json()

    def repo_exists(self, github_repo: str) -> bool:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}")
        if response.status_code == 404:
            return False
        response.raise_for_status()
        return True

    def repo_owner_login(self, github_repo: str) -> str:
        data = self.get_repo(github_repo)
        owner = data.get("owner") or {}
        login = owner.get("login")
        if not login:
            raise ValueError(f"unable to resolve owner login for {github_repo}")
        return str(login)

    def repo_parent_full_name(self, github_repo: str) -> str:
        data = self.get_repo(github_repo)
        parent = data.get("parent") or {}
        full_name = parent.get("full_name")
        return str(full_name).strip() if full_name else ""

    def create_fork(
        self,
        upstream_repo: str,
        *,
        organization: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        owner, repo = self.split_repo(upstream_repo)
        payload: dict[str, Any] = {}
        if organization:
            payload["organization"] = organization
        if name:
            payload["name"] = name
        response = self._http.post(
            f"/repos/{owner}/{repo}/forks",
            json=payload or None,
        )
        response.raise_for_status()
        return response.json()

    def get_branch_sha(self, github_repo: str, branch: str) -> str | None:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}/branches/{branch}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        commit = response.json().get("commit") or {}
        sha = commit.get("sha")
        return normalize_sha(str(sha)) if sha else None

    def wait_for_branch_sha(
        self,
        github_repo: str,
        branch: str,
        expected_sha: str,
        *,
        attempts: int = 10,
        delay_seconds: float = 1.0,
    ) -> bool:
        expected = normalize_sha(expected_sha)
        for _ in range(max(1, attempts)):
            current = self.get_branch_sha(github_repo, branch)
            if current and current == expected:
                return True
            time.sleep(delay_seconds)
        return False

    def find_pull_request_by_head(
        self,
        github_repo: str,
        head: str,
        *,
        state: str = "open",
    ) -> int | None:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(
            f"/repos/{owner}/{repo}/pulls",
            params={"head": head, "state": state, "per_page": 1},
        )
        response.raise_for_status()
        items = response.json()
        if not isinstance(items, list) or not items:
            return None
        number = items[0].get("number")
        return int(number) if number is not None else None

    def get_pull_request(self, github_repo: str, github_pr: int) -> dict[str, Any]:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}/pulls/{github_pr}")
        response.raise_for_status()
        return response.json()

    def get_pr_state(self, github_repo: str, github_pr: int) -> str | None:
        data = self.get_pull_request(github_repo, github_pr)
        state = data.get("state")
        return str(state).strip().lower() if state else None

    def create_pull_request(
        self,
        github_repo: str,
        *,
        title: str,
        body: str,
        head: str,
        base: str,
        maintainer_can_modify: bool = False,
    ) -> int:
        owner, repo = self.split_repo(github_repo)
        response = self._http.post(
            f"/repos/{owner}/{repo}/pulls",
            json={
                "title": title,
                "head": head,
                "body": body,
                "base": base,
                "maintainer_can_modify": maintainer_can_modify,
            },
        )
        if response.status_code == 422:
            detail = self.http_error_detail(
                httpx.HTTPStatusError(
                    "pull create failed",
                    request=response.request,
                    response=response,
                )
            )
            raise httpx.HTTPStatusError(
                detail,
                request=response.request,
                response=response,
            )
        response.raise_for_status()
        return int(response.json()["number"])

    def update_pull_request(
        self,
        github_repo: str,
        github_pr: int,
        *,
        title: str | None = None,
        body: str | None = None,
        state: str | None = None,
    ) -> None:
        owner, repo = self.split_repo(github_repo)
        payload: dict[str, Any] = {}
        if title is not None:
            payload["title"] = title
        if body is not None:
            payload["body"] = body
        if state is not None:
            payload["state"] = state
        if not payload:
            return
        response = self._http.patch(
            f"/repos/{owner}/{repo}/pulls/{github_pr}",
            json=payload,
        )
        response.raise_for_status()

    def close_pull_request(self, github_repo: str, github_pr: int) -> None:
        self.update_pull_request(github_repo, github_pr, state="closed")

    def delete_branch(self, github_repo: str, branch: str) -> bool:
        """Delete a branch ref. Returns True when the branch is gone."""
        owner, repo = self.split_repo(github_repo)
        response = self._http.delete(f"/repos/{owner}/{repo}/git/refs/heads/{branch}")
        if response.status_code == 204:
            return True
        if response.status_code == 404:
            return True
        if response.status_code == 422:
            try:
                detail = str((response.json() or {}).get("message") or "").lower()
            except ValueError:
                detail = (response.text or "").lower()
            if "reference does not exist" in detail:
                return True
        response.raise_for_status()
        return True

    def add_labels(self, github_repo: str, github_pr: int, labels: list[str]) -> list[str]:
        if not labels:
            return []
        owner, repo = self.split_repo(github_repo)
        response = self._http.post(
            f"/repos/{owner}/{repo}/issues/{github_pr}/labels",
            json={"labels": labels},
        )
        response.raise_for_status()
        applied = response.json()
        return [str(item.get("name") or "") for item in applied if item.get("name")]

    def list_issue_labels(self, github_repo: str, github_pr: int) -> list[str]:
        owner, repo = self.split_repo(github_repo)
        response = self._http.get(f"/repos/{owner}/{repo}/issues/{github_pr}/labels")
        response.raise_for_status()
        items = response.json()
        if not isinstance(items, list):
            return []
        return [str(item.get("name") or "") for item in items if item.get("name")]

    def fetch_closing_issue_numbers_graphql(
        self,
        github_repo: str,
        github_pr: int,
    ) -> Optional[list[int]]:
        """Return GraphQL closingIssuesReferences, or None if the query failed.

        Used by issue-link reconcile so UI unlink (GraphQL drop) is not masked
        by lingering managed ``Fixes #N`` body lines. Callers must not treat
        None as an empty link set.
        """
        owner, repo = self.split_repo(github_repo)
        return self._closing_issue_numbers_graphql(owner, repo, github_pr)

    def _closing_issue_numbers_graphql(
        self, owner: str, repo: str, number: int
    ) -> Optional[list[int]]:
        query = """
        query($owner: String!, $name: String!, $number: Int!) {
          repository(owner: $owner, name: $name) {
            pullRequest(number: $number) {
              closingIssuesReferences(first: 50) {
                nodes { number }
              }
            }
          }
        }
        """
        try:
            response = self._http.post(
                "/graphql",
                json={
                    "query": query,
                    "variables": {"owner": owner, "name": repo, "number": int(number)},
                },
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError:
            return None
        if not isinstance(payload, dict) or payload.get("errors"):
            return None
        try:
            nodes = (
                payload["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"]
            )
        except (KeyError, TypeError):
            return None
        if not isinstance(nodes, list):
            return None
        seen: set[int] = set()
        numbers: list[int] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            try:
                issue_number = int(node.get("number"))
            except (TypeError, ValueError):
                continue
            if issue_number in seen:
                continue
            seen.add(issue_number)
            numbers.append(issue_number)
        return numbers
