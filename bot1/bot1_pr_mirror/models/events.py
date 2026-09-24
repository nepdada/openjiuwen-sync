"""GitHub pull_request webhook event models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

SUPPORTED_ACTIONS = frozenset(
    {
        "opened",
        "synchronize",
        "reopened",
        "closed",
        "edited",
        "labeled",
        "unlabeled",
    }
)


@dataclass(frozen=True)
class PullRequestEvent:
    action: str
    delivery_id: str
    github_pr: int
    head_repo: str
    head_ref: str
    head_sha: str
    base_repo: str
    base_ref: str
    base_sha: str
    merged: bool
    pr_title: str
    pr_url: str
    github_user: str
    pr_body: str = ""
    labels: tuple[str, ...] = ()

    @property
    def github_repo(self) -> str:
        """Upstream repository where the PR is opened (alias for base_repo)."""
        return self.base_repo

    @property
    def base_branch(self) -> str:
        """Target branch on the upstream repo (alias for base_ref)."""
        return self.base_ref

    @property
    def is_fork_pr(self) -> bool:
        return self.head_repo != self.base_repo

    @property
    def is_cleanup(self) -> bool:
        return self.action == "closed"

    @property
    def state_key(self) -> str:
        return f"{self.base_repo}#{self.github_pr}"


def _repo_full_name(repository: dict[str, Any]) -> str:
    full_name = repository.get("full_name")
    if full_name:
        return str(full_name)
    owner = (repository.get("owner") or {}).get("login", "")
    name = repository.get("name", "")
    return f"{owner}/{name}".strip("/")


def _labels_from_pull(pull_request: dict[str, Any]) -> tuple[str, ...]:
    raw = pull_request.get("labels")
    if not isinstance(raw, list):
        return ()
    names: list[str] = []
    for item in raw:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("title") or "").strip()
        else:
            name = ""
        if name and name not in names:
            names.append(name)
    return tuple(names)


def parse_pull_request_event(
    payload: dict[str, Any],
    *,
    delivery_id: str = "",
) -> Optional[PullRequestEvent]:
    if payload.get("action") not in SUPPORTED_ACTIONS:
        return None
    pull_request = payload.get("pull_request")
    repository = payload.get("repository")
    if not isinstance(pull_request, dict) or not isinstance(repository, dict):
        return None

    number = pull_request.get("number")
    head = pull_request.get("head") or {}
    base = pull_request.get("base") or {}
    head_sha = head.get("sha")
    head_ref = head.get("ref")
    base_ref = base.get("ref")
    base_sha = base.get("sha")
    if number is None or not head_sha or not head_ref or not base_ref or not base_sha:
        return None

    base_repo = _repo_full_name(base.get("repo") or repository)
    head_repo = _repo_full_name(head.get("repo") or repository)
    user = pull_request.get("user") or {}
    github_user = str(user.get("login") or "").strip()

    return PullRequestEvent(
        action=str(payload["action"]),
        delivery_id=delivery_id,
        github_pr=int(number),
        head_repo=head_repo,
        head_ref=str(head_ref),
        head_sha=str(head_sha),
        base_repo=base_repo,
        base_ref=str(base_ref),
        base_sha=str(base_sha),
        merged=bool(pull_request.get("merged")),
        pr_title=str(pull_request.get("title") or ""),
        pr_url=str(pull_request.get("html_url") or ""),
        github_user=github_user,
        pr_body=str(pull_request.get("body") or ""),
        labels=_labels_from_pull(pull_request),
    )


def pull_request_event_from_api(
    pull_request: dict[str, Any],
    *,
    action: str = "synchronize",
    delivery_id: str = "",
    repository: Optional[dict[str, Any]] = None,
) -> PullRequestEvent:
    """Build an event from ``GET /repos/{owner}/{repo}/pulls`` or ``pulls/{number}`` JSON."""
    number = pull_request.get("number")
    head = pull_request.get("head") or {}
    base = pull_request.get("base") or {}
    head_sha = head.get("sha")
    head_ref = head.get("ref")
    base_ref = base.get("ref")
    base_sha = base.get("sha")
    if number is None or not head_sha or not head_ref or not base_ref or not base_sha:
        raise ValueError("incomplete pull request payload from GitHub API")

    base_repo = _repo_full_name(base.get("repo") or repository or {})
    head_repo = _repo_full_name(head.get("repo") or repository or {})
    if not base_repo or "/" not in base_repo:
        raise ValueError("unable to resolve base repository from pull request payload")
    if not head_repo or "/" not in head_repo:
        head_repo = base_repo
    user = pull_request.get("user") or {}
    github_user = str(user.get("login") or "").strip()
    state = str(pull_request.get("state") or "").lower()
    resolved_action = action
    if state == "closed" and action != "closed":
        resolved_action = "closed"

    return PullRequestEvent(
        action=resolved_action,
        delivery_id=delivery_id,
        github_pr=int(number),
        head_repo=head_repo,
        head_ref=str(head_ref),
        head_sha=str(head_sha),
        base_repo=base_repo,
        base_ref=str(base_ref),
        base_sha=str(base_sha),
        merged=bool(pull_request.get("merged")),
        pr_title=str(pull_request.get("title") or ""),
        pr_url=str(pull_request.get("html_url") or ""),
        github_user=github_user,
        pr_body=str(pull_request.get("body") or ""),
        labels=_labels_from_pull(pull_request),
    )
