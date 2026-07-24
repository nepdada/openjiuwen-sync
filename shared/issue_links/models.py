"""Pure data records for bidirectional issue-link reconciliation.

Fresh copies of the shapes Bot1 keeps in ``bot1_pr_mirror.models.state`` —
defined here so ``shared`` never imports Bot1.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class IssueLinkTombstone:
    github_issue: int
    gitcode_issue: int
    removed_by: str
    removed_at: str
    reason: str = ""


@dataclass(frozen=True)
class PendingIssueLink:
    side: str
    issue: int
    reason: str
    first_seen_at: str
    last_attempt_at: str
    attempts: int = 1


@dataclass(frozen=True)
class SideLinkObservation:
    """Issue-link observations read from one platform side.

    ``managed_issues`` are **this platform's** issue numbers parsed from the
    fenced Related Issues block (GitHub: ``Fixes #N``; GitCode: local issue
    markdown links). Opposite-platform numbers are never stored here.
    """

    native_github_issues: list[int] = field(default_factory=list)
    native_gitcode_issues: list[int] = field(default_factory=list)
    managed_issues: list[int] = field(default_factory=list)
    managed_block_hash: Optional[str] = None
    legacy_github_issues: list[int] = field(default_factory=list)
    legacy_gitcode_issues: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class IssueLinkReconcilePlan:
    """Pure next-state plan for symmetric issue-link materialization."""

    desired_pairs: list[tuple[int, int]]
    known_pairs: list[tuple[int, int]]
    tombstones: list[IssueLinkTombstone]
    pending: list[PendingIssueLink]
    clear_tombstone_keys: list[tuple[int, int]] = field(default_factory=list)
