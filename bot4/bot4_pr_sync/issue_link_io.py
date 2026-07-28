"""GitHub + GitCode IO helpers for Bot4 issue-link reconciliation.

Bot4 only ever writes the neutral fenced Related Issues block
(``NEUTRAL_FENCE_MARKERS``) on both platforms — never Bot1's legacy fence, and
never GitCode's native issue-link association API. Reads still observe
whatever fence/native state is present (including Bot1's own writes) so the
shared planner can reconcile symmetrically across both bots.

GitHub reads/writes use the GitHub App (upstream) client (``self._github`` on
the reconciler) — never the fork PAT client. GitCode reads/writes use the
``gitcode_api.GitCode`` client for the mirror MR's own repo.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Optional

import httpx
from gitcode_api import GitCode
from gitcode_api._exceptions import GitCodeAPIError

from bot4_pr_sync.github_client import GitHubSyncClient
from shared.issue_links import (
    NEUTRAL_FENCE_MARKERS,
    body_has_managed_related_issues_fence,
    related_issues_block_hash,
    remove_legacy_bot1_issue_link_lines,
    render_related_issues_block,
    upsert_related_issues_block,
)
from shared.logging.console import log
from shared.pr_pair_line import format_pr_pair_line, upsert_pr_pair_line

__all__ = [
    "read_github_pr_body",
    "read_github_native_closing_issues",
    "ensure_github_related_issues_block",
    "ensure_github_pr_pair_line",
    "list_gitcode_linked_issue_numbers",
    "read_gitcode_mr_body",
    "read_gitcode_issue_link_observation",
    "ensure_gitcode_related_issues_block",
    "ensure_gitcode_pr_pair_line",
    "is_gitcode_rate_limited",
]


def _sort_issue_pairs(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    normalized: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for github_n, gitcode_n in pairs:
        try:
            pair = (int(github_n), int(gitcode_n))
        except (TypeError, ValueError):
            continue
        if pair[0] <= 0 or pair[1] <= 0 or pair in seen:
            continue
        seen.add(pair)
        normalized.append(pair)
    normalized.sort(key=lambda item: (item[0], item[1]))
    return normalized


# --- GitHub (upstream, App client) --------------------------------------


def read_github_pr_body(github: GitHubSyncClient, github_repo: str, github_pr: int) -> str:
    """Fetch the current GitHub PR body. Raises on API failure."""
    pr = github.get_pull_request(github_repo, github_pr)
    return str(pr.get("body") or "")


def read_github_native_closing_issues(
    github: GitHubSyncClient, github_repo: str, github_pr: int
) -> Optional[list[int]]:
    """GraphQL-only closing issue numbers, or ``None`` if the query failed.

    Callers must not treat ``None`` as an empty link set (see
    ``GitHubSyncClient.fetch_closing_issue_numbers_graphql``).
    """
    return github.fetch_closing_issue_numbers_graphql(github_repo, github_pr)


def ensure_github_related_issues_block(
    github: GitHubSyncClient,
    *,
    github_repo: str,
    github_pr: int,
    pairs: list[tuple[int, int]],
    gitcode_owner: str,
    gitcode_repo: str,
) -> Optional[tuple[list[tuple[int, int]], Optional[str]]]:
    """Materialize GitHub-local ``Fixes #N`` lines for mapped pairs in the neutral fence."""
    try:
        current = read_github_pr_body(github, github_repo, github_pr)
    except httpx.HTTPError as exc:
        log("bot4", f"fetch GitHub PR {github_repo}#{github_pr} related-issues block failed: {exc}")
        return None

    cleaned = remove_legacy_bot1_issue_link_lines(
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
        markers=NEUTRAL_FENCE_MARKERS,
    )
    block_hash: Optional[str]
    if wanted_pairs:
        updated = upsert_related_issues_block(cleaned, block)
        block_hash = related_issues_block_hash(block)
    else:
        updated = (
            upsert_related_issues_block(cleaned, "")
            if body_has_managed_related_issues_fence(cleaned)
            else cleaned
        )
        block_hash = None

    if updated != current:
        try:
            github.update_pull_request(github_repo, github_pr, body=updated)
        except httpx.HTTPError as exc:
            log(
                "bot4",
                f"related-issues body update failed on GitHub PR {github_repo}#{github_pr}: {exc}",
            )
            return None
    return wanted_pairs, block_hash


def ensure_github_pr_pair_line(
    github: GitHubSyncClient,
    *,
    github_repo: str,
    github_pr: int,
    gitcode_mr: int,
    gitcode_owner: str,
    gitcode_repo: str,
) -> bool:
    """Ensure visible ``Paired: GitHub #N ↔ GitCode !M`` on the GitHub PR body."""
    if int(github_pr) <= 0 or int(gitcode_mr) <= 0:
        return False
    try:
        current = read_github_pr_body(github, github_repo, github_pr)
    except httpx.HTTPError as exc:
        log(
            "bot4",
            f"fetch GitHub PR {github_repo}#{github_pr} for pair line failed: {exc}",
        )
        return False
    updated = upsert_pr_pair_line(
        current,
        github_pr=github_pr,
        gitcode_mr=gitcode_mr,
        github_repo=github_repo,
        gitcode_owner=gitcode_owner,
        gitcode_repo=gitcode_repo,
    )
    needle = format_pr_pair_line(
        github_pr=github_pr,
        gitcode_mr=gitcode_mr,
        github_repo=github_repo,
        gitcode_owner=gitcode_owner,
        gitcode_repo=gitcode_repo,
    )
    if updated == current and needle in current:
        return True
    try:
        github.update_pull_request(github_repo, github_pr, body=updated)
    except httpx.HTTPError as exc:
        log(
            "bot4",
            f"pair line update failed on GitHub PR {github_repo}#{github_pr}: {exc}",
        )
        return False
    log(
        "bot4",
        f"wrote pair line on GitHub PR {github_repo}#{github_pr} "
        f"(GitHub #{github_pr} ↔ GitCode !{gitcode_mr})",
    )
    return True


# --- GitCode (mirror MR repo) --------------------------------------------


def is_gitcode_rate_limited(exc: BaseException) -> bool:
    """Detect GitCode per-user API rate limits (HTTP 429 / payload text)."""
    if isinstance(exc, GitCodeAPIError):
        if exc.status_code == 429:
            return True
        payload = exc.payload
        if isinstance(payload, dict):
            error_code = payload.get("error_code")
            if error_code == 429 or str(error_code) == "429":
                return True
    text = str(exc).lower()
    if "429" in text and ("too large" in text or "too many" in text):
        return True
    return "the number of times the user invokes this api is too large" in text


def _issue_number(issue: object) -> Optional[int]:
    raw = getattr(issue, "number", None)
    if raw is None and isinstance(issue, Mapping):
        raw = issue.get("number")
    try:
        number = int(raw)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def list_gitcode_linked_issue_numbers(
    gitcode: GitCode, *, owner: str, repo: str, pr_number: int
) -> list[int]:
    """Return issue numbers from GitCode's native MR<->issue association API."""
    try:
        issues = gitcode.pulls.list_issues(number=pr_number, owner=owner, repo=repo)
    except GitCodeAPIError as exc:
        if is_gitcode_rate_limited(exc):
            raise
        log("bot4", f"list linked issues for MR {owner}/{repo}!{pr_number} failed: {exc}")
        return []
    numbers: list[int] = []
    seen: set[int] = set()
    for issue in issues or []:
        number = _issue_number(issue)
        if number is None or number in seen:
            continue
        seen.add(number)
        numbers.append(number)
    return numbers


def read_gitcode_mr_body(gitcode: GitCode, *, owner: str, repo: str, pr_number: int) -> str:
    """Fetch the current GitCode MR body. Raises ``GitCodeAPIError`` on failure."""
    pull = gitcode.pulls.get(number=pr_number, owner=owner, repo=repo)
    body = getattr(pull, "body", None)
    if body is None and isinstance(pull, Mapping):
        body = pull.get("body")
    if body is None:
        body = getattr(pull, "description", None)
    return str(body or "")


def read_gitcode_issue_link_observation(
    gitcode: GitCode, *, owner: str, repo: str, pr_number: int
) -> tuple[list[int], str]:
    """One-shot GitCode read for reconcile: native links + MR body.

    Uses ``pulls.list_issues`` + a single ``pulls.get`` (no duplicate body fetch).
    Rate-limit errors propagate so the poller can back off.
    """
    native = list_gitcode_linked_issue_numbers(
        gitcode, owner=owner, repo=repo, pr_number=pr_number
    )
    try:
        body = read_gitcode_mr_body(
            gitcode, owner=owner, repo=repo, pr_number=pr_number
        )
    except GitCodeAPIError as exc:
        if is_gitcode_rate_limited(exc):
            raise
        log(
            "bot4",
            f"fetch GitCode MR {owner}/{repo}!{pr_number} body for issue-link "
            f"observation failed: {exc}",
        )
        body = ""
    return native, body


def ensure_gitcode_related_issues_block(
    gitcode: GitCode,
    *,
    owner: str,
    repo: str,
    pr_number: int,
    pairs: list[tuple[int, int]],
    github_repo: str,
) -> Optional[tuple[list[tuple[int, int]], Optional[str]]]:
    """Materialize mapped issue pairs in the neutral fenced MR body block."""
    try:
        current = read_gitcode_mr_body(gitcode, owner=owner, repo=repo, pr_number=pr_number)
    except GitCodeAPIError as exc:
        if is_gitcode_rate_limited(exc):
            raise
        log("bot4", f"fetch GitCode MR {owner}/{repo}!{pr_number} related-issues block failed: {exc}")
        return None

    cleaned = remove_legacy_bot1_issue_link_lines(
        current,
        gitcode_owner=owner,
        gitcode_repo=repo,
    )
    wanted_pairs = _sort_issue_pairs(list(pairs))
    block = render_related_issues_block(
        side="gitcode",
        pairs=wanted_pairs,
        github_repo=github_repo,
        gitcode_owner=owner,
        gitcode_repo=repo,
        markers=NEUTRAL_FENCE_MARKERS,
    )
    block_hash: Optional[str]
    if wanted_pairs:
        updated = upsert_related_issues_block(cleaned, block)
        block_hash = related_issues_block_hash(block)
    else:
        updated = (
            upsert_related_issues_block(cleaned, "")
            if body_has_managed_related_issues_fence(cleaned)
            else cleaned
        )
        block_hash = None

    if updated != current:
        try:
            gitcode.pulls.update(number=pr_number, owner=owner, repo=repo, body=updated)
        except GitCodeAPIError as exc:
            if is_gitcode_rate_limited(exc):
                raise
            log(
                "bot4",
                f"related-issues body update failed on GitCode MR {owner}/{repo}!{pr_number}: {exc}",
            )
            return None
    return wanted_pairs, block_hash


def ensure_gitcode_pr_pair_line(
    gitcode: GitCode,
    *,
    owner: str,
    repo: str,
    pr_number: int,
    github_pr: int,
    gitcode_mr: int,
    github_repo: str,
) -> bool:
    """Ensure visible ``Paired: GitHub #N ↔ GitCode !M`` on the GitCode MR body."""
    if int(github_pr) <= 0 or int(gitcode_mr) <= 0:
        return False
    try:
        current = read_gitcode_mr_body(
            gitcode, owner=owner, repo=repo, pr_number=pr_number
        )
    except GitCodeAPIError as exc:
        log(
            "bot4",
            f"fetch GitCode MR {owner}/{repo}!{pr_number} for pair line failed: {exc}",
        )
        return False
    updated = upsert_pr_pair_line(
        current,
        github_pr=github_pr,
        gitcode_mr=gitcode_mr,
        github_repo=github_repo,
        gitcode_owner=owner,
        gitcode_repo=repo,
    )
    needle = format_pr_pair_line(
        github_pr=github_pr,
        gitcode_mr=gitcode_mr,
        github_repo=github_repo,
        gitcode_owner=owner,
        gitcode_repo=repo,
    )
    if updated == current and needle in current:
        return True
    try:
        gitcode.pulls.update(
            number=pr_number, owner=owner, repo=repo, body=updated
        )
    except GitCodeAPIError as exc:
        log(
            "bot4",
            f"pair line update failed on GitCode MR {owner}/{repo}!{pr_number}: {exc}",
        )
        return False
    log(
        "bot4",
        f"wrote pair line on GitCode MR {owner}/{repo}!{pr_number} "
        f"(GitHub #{github_pr} ↔ GitCode !{gitcode_mr})",
    )
    return True
