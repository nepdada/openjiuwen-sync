"""Pure bidirectional issue-link reconcile planner (GitHub <-> GitCode)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Optional

from shared.issue_links.models import (
    IssueLinkReconcilePlan,
    IssueLinkTombstone,
    PendingIssueLink,
    SideLinkObservation,
)

__all__ = ["plan_issue_link_reconcile"]


def _dedupe_positive_ints(values: Iterable[object]) -> list[int]:
    numbers: list[int] = []
    seen: set[int] = set()
    for raw in values:
        try:
            number = int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if number <= 0 or number in seen:
            continue
        seen.add(number)
        numbers.append(number)
    return numbers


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


def plan_issue_link_reconcile(
    *,
    known_pairs: list[tuple[int, int]],
    tombstones: list[IssueLinkTombstone],
    github: SideLinkObservation,
    gitcode: SideLinkObservation,
    last_github_managed_hash: Optional[str],
    last_gitcode_managed_hash: Optional[str],
    lookup_from_github: Callable[[int], Optional[tuple[str, int]]],
    lookup_from_gitcode: Callable[[int], Optional[tuple[str, int]]],
    preferred_github_repo: str,
    preferred_gitcode_repo: str,
    now_iso: str,
    prev_github_native_issues: Optional[list[int]] = None,
    github_native_observation_ok: bool = True,
) -> IssueLinkReconcilePlan:
    """Plan desired pairs, delete intents, and unresolved one-sided links.

    Native and legacy observations always contribute to presence. Parsed
    managed-block **local** issue numbers only contribute to *presence*
    (unlink detection) when the observed managed-block hash does not match
    the last hash Bot1 itself wrote for that side — a matching hash means
    the block is an untouched echo of Bot1's own last write.

    Managed local issues always contribute to ``current_pairs`` (via Bot3
    lookup and/or ``known_pairs`` reconstruction), regardless of echo status,
    so tombstones can still subtract them.

    GitHub UI unlink often clears GraphQL ``closingIssuesReferences`` while
    leaving Bot1's managed ``Fixes #N`` in the PR body. When a successful
    GraphQL read shows an issue that was present last poll is gone now, that
    drop forces GitHub absence even if managed Fixes remain — so materialize
    can remove the fence line and sync GitCode.
    """
    github_managed_issues = set(_dedupe_positive_ints(github.managed_issues))
    gitcode_managed_issues = set(_dedupe_positive_ints(gitcode.managed_issues))

    gitcode_managed_is_echo = gitcode.managed_block_hash == last_gitcode_managed_hash

    github_native_legacy = set(
        _dedupe_positive_ints(
            [*github.native_github_issues, *github.legacy_github_issues]
        )
    )
    gitcode_native_legacy = set(
        _dedupe_positive_ints(
            [*gitcode.native_gitcode_issues, *gitcode.legacy_gitcode_issues]
        )
    )
    # GitHub: Bot1's managed ``Fixes #N`` lines ARE the platform association
    # (sidebar/closing refs come from body keywords). Always count them in
    # presence — echo exclusion here falsely tombstones removed_by=github and
    # deletes the GitCode fence on the next poll.
    #
    # GitCode: native UI associations are separate from the managed markdown
    # fence. When the fence hash matches Bot1's last write, exclude managed
    # from presence so a native UI unlink can still create a tombstone.
    github_presence = github_native_legacy | github_managed_issues
    gitcode_presence = gitcode_native_legacy | (
        set() if gitcode_managed_is_echo else gitcode_managed_issues
    )

    # GraphQL drop: previous poll had the issue in native GraphQL; this poll's
    # successful GraphQL read no longer lists it (UI unlink). Force absent.
    github_graphql_dropped: set[int] = set()
    if github_native_observation_ok and prev_github_native_issues is not None:
        prev_native = set(_dedupe_positive_ints(prev_github_native_issues))
        current_native = set(_dedupe_positive_ints(github.native_github_issues))
        github_graphql_dropped = prev_native - current_native

    current_pairs: set[tuple[int, int]] = set()
    pending: list[PendingIssueLink] = []

    def _pending(side: str, issue: int, reason: str) -> None:
        pending.append(
            PendingIssueLink(
                side=side,
                issue=issue,
                reason=reason,
                first_seen_at=now_iso,
                last_attempt_at=now_iso,
                attempts=1,
            )
        )

    def _map_github_issue(github_issue: int, *, allow_pending: bool) -> None:
        mapped = lookup_from_github(github_issue)
        if mapped is None:
            if allow_pending:
                _pending("github", github_issue, "bot3_mapping_not_found")
            return
        mapped_repo, gitcode_issue = mapped
        try:
            gitcode_issue = int(gitcode_issue)
        except (TypeError, ValueError):
            if allow_pending:
                _pending("github", github_issue, "bot3_mapping_not_found")
            return
        if (
            gitcode_issue <= 0
            or not str(mapped_repo or "").strip()
            or str(mapped_repo).strip() != preferred_gitcode_repo.strip()
        ):
            if allow_pending:
                reason = (
                    "cross_repo_unsupported"
                    if str(mapped_repo or "").strip()
                    else "bot3_mapping_not_found"
                )
                _pending("github", github_issue, reason)
            return
        current_pairs.add((github_issue, gitcode_issue))

    def _map_gitcode_issue(gitcode_issue: int, *, allow_pending: bool) -> None:
        mapped = lookup_from_gitcode(gitcode_issue)
        if mapped is None:
            if allow_pending:
                _pending("gitcode", gitcode_issue, "bot3_mapping_not_found")
            return
        mapped_repo, github_issue = mapped
        try:
            github_issue = int(github_issue)
        except (TypeError, ValueError):
            if allow_pending:
                _pending("gitcode", gitcode_issue, "bot3_mapping_not_found")
            return
        if (
            github_issue <= 0
            or not str(mapped_repo or "").strip()
            or str(mapped_repo).strip() != preferred_github_repo.strip()
        ):
            if allow_pending:
                reason = (
                    "cross_repo_unsupported"
                    if str(mapped_repo or "").strip()
                    else "bot3_mapping_not_found"
                )
                _pending("gitcode", gitcode_issue, reason)
            return
        current_pairs.add((github_issue, gitcode_issue))

    for github_issue in sorted(github_native_legacy | github_managed_issues):
        _map_github_issue(
            github_issue,
            allow_pending=github_issue in github_native_legacy,
        )

    for gitcode_issue in sorted(gitcode_native_legacy | gitcode_managed_issues):
        _map_gitcode_issue(
            gitcode_issue,
            allow_pending=gitcode_issue in gitcode_native_legacy,
        )

    # Reconstruct pairs from known state when managed block still lists a
    # local issue but Bot3 lookup is temporarily unavailable.
    for github_issue, gitcode_issue in _sort_issue_pairs(known_pairs):
        if (
            github_issue in github_managed_issues
            or gitcode_issue in gitcode_managed_issues
        ):
            current_pairs.add((github_issue, gitcode_issue))

    normalized_known = set(_sort_issue_pairs(known_pairs))
    active: dict[tuple[int, int], IssueLinkTombstone] = {}
    cleared: set[tuple[int, int]] = set()
    revoked: set[tuple[int, int]] = set()
    existing_tombstone_keys: set[tuple[int, int]] = set()

    def _github_present(issue: int) -> bool:
        if issue in github_graphql_dropped:
            return False
        return issue in github_presence

    for tombstone in tombstones:
        key = (int(tombstone.github_issue), int(tombstone.gitcode_issue))
        if key[0] <= 0 or key[1] <= 0 or tombstone.removed_by not in {
            "github",
            "gitcode",
        }:
            continue
        existing_tombstone_keys.add(key)
        github_present = _github_present(key[0])
        gitcode_present = key[1] in gitcode_presence
        removed_side_present = (
            github_present if tombstone.removed_by == "github" else gitcode_present
        )
        if not github_present and not gitcode_present:
            cleared.add(key)
            continue
        if removed_side_present:
            cleared.add(key)
            revoked.add(key)
            continue
        active[key] = tombstone

    for github_issue, gitcode_issue in sorted(normalized_known):
        key = (github_issue, gitcode_issue)
        github_present = _github_present(github_issue)
        gitcode_present = gitcode_issue in gitcode_presence
        if key in revoked:
            continue
        if not github_present and not gitcode_present:
            active.pop(key, None)
            if key in existing_tombstone_keys:
                cleared.add(key)
        elif not github_present:
            if key not in active or active[key].removed_by != "github":
                active[key] = IssueLinkTombstone(
                    github_issue=github_issue,
                    gitcode_issue=gitcode_issue,
                    removed_by="github",
                    removed_at=now_iso,
                )
        elif not gitcode_present:
            if key not in active or active[key].removed_by != "gitcode":
                active[key] = IssueLinkTombstone(
                    github_issue=github_issue,
                    gitcode_issue=gitcode_issue,
                    removed_by="gitcode",
                    removed_at=now_iso,
                )

    desired = sorted(current_pairs - set(active))
    next_tombstones = [active[key] for key in sorted(active)]
    return IssueLinkReconcilePlan(
        desired_pairs=desired,
        known_pairs=desired,
        tombstones=next_tombstones,
        pending=pending,
        clear_tombstone_keys=sorted(cleared),
    )
