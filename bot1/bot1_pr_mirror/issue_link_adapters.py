"""Convert Bot1 issue-link state records <-> shared issue-link types.

Bot1's on-disk state (``bot1_pr_mirror.models.state``) stays the source of
truth for persistence (``to_dict`` / ``from_dict``). The pure planner in
``shared.issue_links.planner`` is duck-typed and works with either shape, but
it *constructs* fresh ``shared.issue_links.models`` instances internally for
new tombstones/pending entries. Handlers convert at the reconcile boundary so
persisted state always uses Bot1's own dataclasses (which the store's
``to_dict``/``from_dict`` know how to serialize).
"""

from __future__ import annotations

from bot1_pr_mirror.models.state import (
    IssueLinkPair,
    IssueLinkTombstone as Bot1IssueLinkTombstone,
    PendingIssueLink as Bot1PendingIssueLink,
)
from shared.issue_links.models import (
    IssueLinkTombstone as SharedIssueLinkTombstone,
    PendingIssueLink as SharedPendingIssueLink,
)

__all__ = [
    "to_shared_tombstone",
    "from_shared_tombstone",
    "to_shared_pending",
    "from_shared_pending",
    "to_shared_pairs",
]


def to_shared_tombstone(bot1_t: Bot1IssueLinkTombstone) -> SharedIssueLinkTombstone:
    """Convert a Bot1 ``models.state.IssueLinkTombstone`` to the shared type."""
    return SharedIssueLinkTombstone(
        github_issue=bot1_t.github_issue,
        gitcode_issue=bot1_t.gitcode_issue,
        removed_by=bot1_t.removed_by,
        removed_at=bot1_t.removed_at,
        reason=bot1_t.reason,
    )


def from_shared_tombstone(shared_t: SharedIssueLinkTombstone) -> Bot1IssueLinkTombstone:
    """Convert a shared ``IssueLinkTombstone`` back to Bot1's on-disk type."""
    return Bot1IssueLinkTombstone(
        github_issue=shared_t.github_issue,
        gitcode_issue=shared_t.gitcode_issue,
        removed_by=shared_t.removed_by,
        removed_at=shared_t.removed_at,
        reason=shared_t.reason,
    )


def to_shared_pending(bot1_p: Bot1PendingIssueLink) -> SharedPendingIssueLink:
    """Convert a Bot1 ``models.state.PendingIssueLink`` to the shared type."""
    return SharedPendingIssueLink(
        side=bot1_p.side,
        issue=bot1_p.issue,
        reason=bot1_p.reason,
        first_seen_at=bot1_p.first_seen_at,
        last_attempt_at=bot1_p.last_attempt_at,
        attempts=bot1_p.attempts,
    )


def from_shared_pending(shared_p: SharedPendingIssueLink) -> Bot1PendingIssueLink:
    """Convert a shared ``PendingIssueLink`` back to Bot1's on-disk type."""
    return Bot1PendingIssueLink(
        side=shared_p.side,
        issue=shared_p.issue,
        reason=shared_p.reason,
        first_seen_at=shared_p.first_seen_at,
        last_attempt_at=shared_p.last_attempt_at,
        attempts=shared_p.attempts,
    )


def to_shared_pairs(known_pairs: list[IssueLinkPair]) -> list[tuple[int, int]]:
    """Flatten Bot1's ``IssueLinkPair`` records into plain ``(github, gitcode)`` tuples."""
    return [(pair.github_issue, pair.gitcode_issue) for pair in known_pairs]
