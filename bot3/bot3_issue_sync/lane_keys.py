"""Resolve Bot3 webhook lane keys (canonical pair vs unmapped)."""

from __future__ import annotations

from typing import Optional, Protocol

from .events import IssueEvent
from .github_events import GitHubIssueEvent
from .state import IssueMapping, issue_key


class _MappingLookup(Protocol):
    def get_issue(self, gitcode_repo: str, number: int) -> Optional[IssueMapping]: ...

    def get_issue_by_github(
        self, github_repo: str, github_issue_number: int
    ) -> Optional[IssueMapping]: ...

    @property
    def mirror_map(self) -> object | None: ...


def _canonical_gitcode(store: _MappingLookup, gitcode_repo: str) -> str:
    mm = getattr(store, "mirror_map", None)
    if mm is None:
        return gitcode_repo
    return mm.canonicalize_gitcode(gitcode_repo)


def _canonical_github(store: _MappingLookup, github_repo: str) -> str:
    mm = getattr(store, "mirror_map", None)
    if mm is None:
        return github_repo
    return mm.canonicalize_github(github_repo)


def canonical_pair_key(gitcode_repo: str, gitcode_iid: int) -> str:
    return f"issue_pair:{issue_key(gitcode_repo, gitcode_iid)}"


def gitcode_unmapped_key(gitcode_repo: str, gitcode_iid: int) -> str:
    return f"gitcode_unmapped:{issue_key(gitcode_repo, gitcode_iid)}"


def github_issue_key(github_repo: str, github_number: int) -> str:
    """Stable lane for all GitHub events on one issue (never switches on mapping)."""
    return f"github_issue:{github_repo}#{github_number}"


def github_unmapped_key(github_repo: str, github_number: int) -> str:
    """Backward-compatible alias for :func:`github_issue_key`."""
    return github_issue_key(github_repo, github_number)


def resolve_gitcode_lane_key(store: _MappingLookup, event: IssueEvent) -> str:
    """GitCode identity is known from the webhook — always use the pair lane.

    Using ``issue_pair`` even before a mapping exists keeps create/update/comment
    on the same GitCode issue strictly serial (avoids unmapped→pair lane split).
    ``store`` is unused but kept for call-site symmetry with the GitHub resolver.
    """
    return canonical_pair_key(
        _canonical_gitcode(store, event.gitcode_repo),
        event.gitcode_issue_number,
    )


def resolve_github_lane_key(store: _MappingLookup, event: GitHubIssueEvent) -> str:
    """Serialize all GitHub events for one GH issue on a stable lane.

    Do **not** switch to ``issue_pair`` when a mapping appears: ``lane_key`` is
    snapshotted at webhook accept, so unmapped→pair switching lets create and
    later label/type/edit run in parallel (GitHub create storms that rewrite
    type/labels via GitCode intermediate webhooks).
    """
    return github_issue_key(
        _canonical_github(store, event.github_repo),
        event.github_issue_number,
    )
