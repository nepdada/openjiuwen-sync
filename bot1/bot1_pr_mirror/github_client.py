"""GitHub REST helpers for PR mirror sync."""

from __future__ import annotations

from typing import Optional
from urllib.parse import quote

import httpx

from bot1_pr_mirror.issue_links import (
    MANAGED_BLOCK_END,
    MANAGED_BLOCK_START,
    append_github_closing_issue_links,
    body_has_github_closing_issue_reference,
    list_managed_github_closing_issue_numbers,
    parse_closing_issue_numbers_from_body,
    related_issues_block_hash,
    remove_legacy_bot1_issue_link_lines,
    remove_github_closing_issue_links,
    render_related_issues_block,
    upsert_related_issues_block,
)
from shared.logging.console import log
from shared.pr_pair_line import upsert_pr_pair_line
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

    def fetch_closing_issue_numbers_graphql(
        self,
        owner: str,
        repo: str,
        number: int,
    ) -> Optional[list[int]]:
        """Return GraphQL closingIssuesReferences, or None if the query failed.

        Used by issue-link reconcile so UI unlink (GraphQL drop) is not masked
        by lingering managed ``Fixes #N`` body lines. Callers must not treat
        None as an empty link set.
        """
        return self._closing_issue_numbers_graphql(owner, repo, number)

    def list_closing_issue_numbers(
        self,
        owner: str,
        repo: str,
        number: int,
        *,
        pr_body: Optional[str] = None,
        include_body: bool = True,
    ) -> list[int]:
        """Return issue numbers linked for auto-close.

        By default unions GraphQL with body closing keywords. Pass
        ``include_body=False`` for GraphQL-only (reconcile unlink detection).
        """
        numbers = self._closing_issue_numbers_graphql(owner, repo, number) or []
        if not include_body:
            return list(numbers)
        body = pr_body
        if body is None:
            try:
                pr = self.get_pull_request(owner, repo, number)
            except httpx.HTTPError:
                return numbers
            body = str(pr.get("body") or "")
        # Always union body closing keywords. GraphQL can lag or omit freshly
        # written managed ``Fixes #N`` lines; body parse keeps presence stable.
        from bot1_pr_mirror.issue_links import _dedupe_positive_ints

        return _dedupe_positive_ints(
            [*numbers, *parse_closing_issue_numbers_from_body(body)]
        )

    def update_pull_request_body(self, owner: str, repo: str, number: int, *, body: str) -> dict:
        """PATCH the pull request description (used to write closing-issue keywords)."""
        response = self._http.patch(
            f"/repos/{owner}/{repo}/pulls/{number}",
            json={"body": body},
        )
        response.raise_for_status()
        return response.json()

    def ensure_pr_pair_line(
        self,
        owner: str,
        repo: str,
        number: int,
        *,
        github_pr: int,
        gitcode_mr: int,
        gitcode_owner: str,
        gitcode_repo: str,
    ) -> bool:
        """Ensure the visible GitHub↔GitCode pairing line is on the GitHub PR body."""
        if int(github_pr) <= 0 or int(gitcode_mr) <= 0:
            return False
        try:
            pr = self.get_pull_request(owner, repo, number)
        except httpx.HTTPError as exc:
            log("bot1", f"fetch GitHub PR #{number} for pair line failed: {exc}")
            return False
        current = str(pr.get("body") or "")
        github_repo = f"{owner}/{repo}"
        updated = upsert_pr_pair_line(
            current,
            github_pr=github_pr,
            gitcode_mr=gitcode_mr,
            github_repo=github_repo,
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
        )
        if updated == current:
            return True
        try:
            self.update_pull_request_body(owner, repo, number, body=updated)
        except httpx.HTTPError as exc:
            log("bot1", f"pair line update failed on GitHub PR #{number}: {exc}")
            return False
        log(
            "bot1",
            f"wrote pair line on GitHub PR #{number} "
            f"(GitHub #{github_pr} ↔ GitCode !{gitcode_mr})",
        )
        return True

    def ensure_related_issues_block(
        self,
        owner: str,
        repo: str,
        number: int,
        pairs: list[tuple[int, int]],
        *,
        github_repo: str,
        gitcode_owner: str,
        gitcode_repo: str,
    ) -> Optional[tuple[list[tuple[int, int]], Optional[str]]]:
        """Materialize GitHub-local Fixes lines for mapped pairs in the fenced block."""
        from bot1_pr_mirror.issue_links import _sort_issue_pairs

        try:
            pr = self.get_pull_request(owner, repo, number)
        except httpx.HTTPError as exc:
            log("bot1", f"fetch GitHub PR #{number} related-issues block failed: {exc}")
            return None

        current = str(pr.get("body") or "")
        updated = remove_legacy_bot1_issue_link_lines(
            current,
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
        )
        wanted_pairs = _sort_issue_pairs(list(pairs))
        block = render_related_issues_block(
            side="github",
            pairs=wanted_pairs,
            github_repo=github_repo,
            gitcode_owner=gitcode_owner,
            gitcode_repo=gitcode_repo,
        )
        block_hash: Optional[str]
        if wanted_pairs:
            updated = upsert_related_issues_block(updated, block)
            block_hash = related_issues_block_hash(block)
        else:
            if MANAGED_BLOCK_START in updated and MANAGED_BLOCK_END in updated:
                updated = upsert_related_issues_block(updated, "")
            block_hash = None

        if updated != current:
            try:
                self.update_pull_request_body(owner, repo, number, body=updated)
            except httpx.HTTPError as exc:
                log("bot1", f"related-issues body update failed on GitHub PR #{number}: {exc}")
                return None
        return wanted_pairs, block_hash

    def ensure_closing_issue_links(
        self,
        owner: str,
        repo: str,
        number: int,
        issue_numbers: list[int],
    ) -> list[int]:
        """Sync bot-managed GitHub closing-issue body lines to ``issue_numbers``.

        GitHub exposes no API to set Development / ``closingIssuesReferences``
        directly. The supported write path is closing keywords in the PR body
        (``Related issue: Fixes #N``). Returns the deduped wanted list.
        """
        wanted: list[int] = []
        seen: set[int] = set()
        for raw in issue_numbers:
            try:
                issue_number = int(raw)
            except (TypeError, ValueError):
                continue
            if issue_number <= 0 or issue_number in seen:
                continue
            seen.add(issue_number)
            wanted.append(issue_number)

        try:
            pr = self.get_pull_request(owner, repo, number)
        except httpx.HTTPError as exc:
            log(
                "bot1",
                f"fetch GitHub PR #{number} body for closing-issue links failed: {exc}",
            )
            return []
        current = str(pr.get("body") or "")

        updated = current
        managed_present = list_managed_github_closing_issue_numbers(updated)
        to_remove = [n for n in managed_present if n not in seen]
        if to_remove:
            updated = remove_github_closing_issue_links(updated, to_remove)

        to_add = [
            n
            for n in wanted
            if not body_has_github_closing_issue_reference(updated, n)
        ]
        if to_add:
            updated = append_github_closing_issue_links(updated, to_add)

        if updated != current:
            try:
                self.update_pull_request_body(owner, repo, number, body=updated)
            except httpx.HTTPError as exc:
                log(
                    "bot1",
                    f"closing-issue body update failed on GitHub PR #{number}: {exc}",
                )
                still = set(list_managed_github_closing_issue_numbers(current))
                return [n for n in wanted if n in still or body_has_github_closing_issue_reference(current, n)]
            if to_remove:
                log(
                    "bot1",
                    f"removed GitHub closing-issue links {to_remove} on PR #{number}",
                )
            if to_add:
                log(
                    "bot1",
                    f"appended GitHub closing-issue links {to_add} on PR #{number}",
                )

        return list(wanted)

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
