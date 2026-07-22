"""GitHub REST helpers for PR mirror sync."""

from __future__ import annotations

from typing import Optional
from urllib.parse import quote

import httpx

from bot1_pr_mirror.issue_links import parse_closing_issue_numbers_from_body
from shared.utils.sha import normalize_sha

CI_RUNNING_LABEL = "ci-running"
CI_TERMINAL_LABELS = ("ci-successful", "ci-failed")
CONFLICTED_LABEL = "conflicted"
# Only remove conflicted when GitHub reports a definite non-conflict state.
# "unknown" means mergeability not computed yet — do not touch labels.
_CLEAR_CONFLICTED_MERGEABLE_STATES = frozenset({"clean", "blocked", "behind", "unstable"})


class GitHubPRClient:
    def __init__(self, token: str, *, timeout: float = 60.0) -> None:
        self._http = httpx.Client(
            base_url="https://api.github.com",
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitHubPRClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def get_pull_request(self, owner: str, repo: str, number: int) -> dict:
        response = self._http.get(f"/repos/{owner}/{repo}/pulls/{number}")
        response.raise_for_status()
        return response.json()

    def list_open_pull_requests(
        self,
        owner: str,
        repo: str,
        *,
        per_page: int = 100,
    ) -> list[dict]:
        """List all open PRs (paginated)."""
        pulls: list[dict] = []
        page = 1
        while True:
            response = self._http.get(
                f"/repos/{owner}/{repo}/pulls",
                params={
                    "state": "open",
                    "per_page": per_page,
                    "page": page,
                    "sort": "updated",
                    "direction": "desc",
                },
            )
            response.raise_for_status()
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            pulls.extend(batch)
            if len(batch) < per_page:
                break
            page += 1
        return pulls

    def clone_url(self, owner: str, repo: str, *, template: str, token: str) -> str:
        return template.format(token=quote(token, safe=""), owner=owner, repo=repo)

    @staticmethod
    def split_repo(full_name: str) -> tuple[str, str]:
        if "/" not in full_name:
            raise ValueError(f"invalid github_repo: {full_name}")
        owner, repo = full_name.split("/", 1)
        return owner, repo

    @staticmethod
    def head_sha_from_pr(data: dict) -> Optional[str]:
        head = data.get("head") or {}
        sha = head.get("sha")
        return normalize_sha(str(sha)) if sha else None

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

    def remove_label(self, github_repo: str, github_pr: int, label: str) -> None:
        if not label:
            return
        owner, repo = self.split_repo(github_repo)
        response = self._http.delete(
            f"/repos/{owner}/{repo}/issues/{github_pr}/labels/{label}",
        )
        if response.status_code == 404:
            return
        response.raise_for_status()

    def mark_ci_running(self, github_repo: str, github_pr: int) -> None:
        for label in CI_TERMINAL_LABELS:
            self.remove_label(github_repo, github_pr, label)
        self.add_labels(github_repo, github_pr, [CI_RUNNING_LABEL])

    def create_issue_comment(self, github_repo: str, github_pr: int, *, body: str) -> dict:
        owner, repo = self.split_repo(github_repo)
        response = self._http.post(
            f"/repos/{owner}/{repo}/issues/{github_pr}/comments",
            json={"body": body},
        )
        response.raise_for_status()
        return response.json()

    def list_closing_issue_numbers(
        self,
        owner: str,
        repo: str,
        number: int,
        *,
        pr_body: Optional[str] = None,
    ) -> list[int]:
        """Return issue numbers linked for auto-close (GraphQL, body keyword fallback)."""
        numbers = self._closing_issue_numbers_graphql(owner, repo, number)
        if numbers:
            return numbers
        body = pr_body
        if body is None:
            try:
                pr = self.get_pull_request(owner, repo, number)
            except httpx.HTTPError:
                return []
            body = str(pr.get("body") or "")
        return parse_closing_issue_numbers_from_body(body)

    def _closing_issue_numbers_graphql(self, owner: str, repo: str, number: int) -> list[int]:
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
            return []
        if not isinstance(payload, dict) or payload.get("errors"):
            return []
        try:
            nodes = (
                payload["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["nodes"]
            )
        except (KeyError, TypeError):
            return []
        if not isinstance(nodes, list):
            return []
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

    @staticmethod
    def pr_has_label(pr: dict, label: str) -> bool:
        for item in pr.get("labels") or []:
            if str(item.get("name") or "") == label:
                return True
        return False

    def sync_conflicted_label(
        self,
        github_repo: str,
        github_pr: int,
        pr: dict,
    ) -> str:
        """Add or remove conflicted label from mergeable_state. Returns none|added|removed."""
        mergeable_state = str(pr.get("mergeable_state") or "").strip()
        if not mergeable_state:
            return "none"

        has_label = self.pr_has_label(pr, CONFLICTED_LABEL)
        if mergeable_state == "dirty":
            if has_label:
                return "none"
            self.add_labels(github_repo, github_pr, [CONFLICTED_LABEL])
            return "added"

        if mergeable_state == "unknown":
            return "none"

        if has_label and mergeable_state in _CLEAR_CONFLICTED_MERGEABLE_STATES:
            self.remove_label(github_repo, github_pr, CONFLICTED_LABEL)
            return "removed"
        return "none"
