"""Pure bidirectional issue-link reconcile planner tests."""

from __future__ import annotations

from bot1_pr_mirror.issue_links import (
    SideLinkObservation,
    plan_issue_link_reconcile,
)
from bot1_pr_mirror.models.state import IssueLinkTombstone


NOW = "2026-07-23T11:00:00+00:00"
GITHUB_REPO = "openJiuwen-ai/test-sync"
GITCODE_REPO = "openJiuwen/agent-core"


def _lookup_from_github(issue: int) -> tuple[str, int] | None:
    mappings = {
        10: (GITCODE_REPO, 20),
        11: (GITCODE_REPO, 21),
        12: ("other/repo", 22),
    }
    return mappings.get(issue)


def _lookup_from_gitcode(issue: int) -> tuple[str, int] | None:
    mappings = {
        20: (GITHUB_REPO, 10),
        21: (GITHUB_REPO, 11),
        22: ("other/repo", 12),
    }
    return mappings.get(issue)


def _plan(
    *,
    known_pairs: list[tuple[int, int]] | None = None,
    tombstones: list[IssueLinkTombstone] | None = None,
    github: SideLinkObservation | None = None,
    gitcode: SideLinkObservation | None = None,
    last_github_managed_hash: str | None = None,
    last_gitcode_managed_hash: str | None = None,
    prev_github_native_issues: list[int] | None = None,
    github_native_observation_ok: bool = True,
):
    return plan_issue_link_reconcile(
        known_pairs=known_pairs or [],
        tombstones=tombstones or [],
        github=github or SideLinkObservation(),
        gitcode=gitcode or SideLinkObservation(),
        last_github_managed_hash=last_github_managed_hash,
        last_gitcode_managed_hash=last_gitcode_managed_hash,
        lookup_from_github=_lookup_from_github,
        lookup_from_gitcode=_lookup_from_gitcode,
        preferred_github_repo=GITHUB_REPO,
        preferred_gitcode_repo=GITCODE_REPO,
        now_iso=NOW,
        prev_github_native_issues=prev_github_native_issues,
        github_native_observation_ok=github_native_observation_ok,
    )


def test_gitcode_unlink_tombstones_and_excludes_from_desired() -> None:
    plan = _plan(
        known_pairs=[(10, 20), (11, 21)],
        github=SideLinkObservation(native_github_issues=[10, 11]),
        gitcode=SideLinkObservation(native_gitcode_issues=[20]),
    )

    assert plan.desired_pairs == [(10, 20)]
    assert plan.known_pairs == [(10, 20)]
    assert [
        (item.github_issue, item.gitcode_issue, item.removed_by, item.removed_at)
        for item in plan.tombstones
    ] == [(11, 21, "gitcode", NOW)]


def test_github_unlink_is_symmetric() -> None:
    plan = _plan(
        known_pairs=[(10, 20), (11, 21)],
        github=SideLinkObservation(native_github_issues=[10]),
        gitcode=SideLinkObservation(native_gitcode_issues=[20, 21]),
    )

    assert plan.desired_pairs == [(10, 20)]
    assert [
        (item.github_issue, item.gitcode_issue, item.removed_by)
        for item in plan.tombstones
    ] == [(11, 21, "github")]


def test_matching_managed_hash_does_not_unlink_when_native_still_present() -> None:
    plan = _plan(
        known_pairs=[(10, 20)],
        github=SideLinkObservation(
            native_github_issues=[10],
            managed_issues=[],
            managed_block_hash="echo",
        ),
        gitcode=SideLinkObservation(
            native_gitcode_issues=[20],
            managed_issues=[],
            managed_block_hash="echo",
        ),
        last_github_managed_hash="echo",
        last_gitcode_managed_hash="echo",
    )

    assert plan.desired_pairs == [(10, 20)]
    assert plan.tombstones == []


def test_matching_managed_hash_never_suppresses_native_unlink() -> None:
    plan = _plan(
        known_pairs=[(10, 20)],
        github=SideLinkObservation(
            native_github_issues=[10],
            managed_block_hash="echo",
        ),
        gitcode=SideLinkObservation(managed_block_hash="echo"),
        last_github_managed_hash="echo",
        last_gitcode_managed_hash="echo",
    )

    assert plan.desired_pairs == []
    assert len(plan.tombstones) == 1
    assert plan.tombstones[0].removed_by == "gitcode"


def test_echoed_github_fixes_block_is_not_false_github_unlink() -> None:
    """GitHub associations are body ``Fixes #N`` in the managed fence.

    After Bot1 writes the fence, the next poll often sees matching managed
    hash (echo) and empty GraphQL/native Development links. Echo must NOT
    drop those Fixes from GitHub presence, or we tombstone removed_by=github
    and delete the GitCode block we just wrote.
    """
    plan = _plan(
        known_pairs=[(71, 24)],
        github=SideLinkObservation(
            native_github_issues=[],
            managed_issues=[71],
            managed_block_hash="gh-echo",
        ),
        gitcode=SideLinkObservation(
            native_gitcode_issues=[24],
            managed_issues=[24],
            managed_block_hash="gc-echo",
        ),
        last_github_managed_hash="gh-echo",
        last_gitcode_managed_hash="gc-echo",
        prev_github_native_issues=[],
    )

    assert plan.desired_pairs == [(71, 24)]
    assert plan.tombstones == []


def test_github_graphql_drop_unlinks_even_when_managed_fixes_remain() -> None:
    """GitHub UI unlink removes closingIssuesReferences but leaves Bot1 Fixes.

    Presence must treat a GraphQL drop (seen last poll, gone now) as github
    unlink so desired clears and materialize removes the managed Fixes line.
    """
    plan = _plan(
        known_pairs=[(10, 20)],
        github=SideLinkObservation(
            native_github_issues=[],
            managed_issues=[10],
            managed_block_hash="gh-echo",
        ),
        gitcode=SideLinkObservation(
            native_gitcode_issues=[20],
            managed_issues=[20],
            managed_block_hash="gc-echo",
        ),
        last_github_managed_hash="gh-echo",
        last_gitcode_managed_hash="gc-echo",
        prev_github_native_issues=[10],
    )

    assert plan.desired_pairs == []
    assert [
        (item.github_issue, item.gitcode_issue, item.removed_by)
        for item in plan.tombstones
    ] == [(10, 20, "github")]


def test_github_graphql_failure_does_not_false_drop() -> None:
    """A failed GraphQL read must not treat every prior native issue as unlinked."""
    plan = _plan(
        known_pairs=[(10, 20)],
        github=SideLinkObservation(
            native_github_issues=[],
            managed_issues=[10],
            managed_block_hash="gh-echo",
        ),
        gitcode=SideLinkObservation(
            native_gitcode_issues=[20],
            managed_issues=[20],
            managed_block_hash="gc-echo",
        ),
        last_github_managed_hash="gh-echo",
        last_gitcode_managed_hash="gc-echo",
        prev_github_native_issues=[10],
        github_native_observation_ok=False,
    )

    assert plan.desired_pairs == [(10, 20)]
    assert plan.tombstones == []


def test_gitcode_native_unlink_with_echoed_managed_fence() -> None:
    """Steady-state: Bot1 fence still lists both pairs, but GitCode native
    dropped 21 (UI unlink). Echo managed must not keep 21 present.
    """
    plan = _plan(
        known_pairs=[(10, 20), (11, 21)],
        github=SideLinkObservation(
            native_github_issues=[10, 11],
            managed_issues=[10, 11],
            managed_block_hash="gh-echo",
        ),
        gitcode=SideLinkObservation(
            native_gitcode_issues=[20],
            managed_issues=[20, 21],
            managed_block_hash="gc-echo",
        ),
        last_github_managed_hash="gh-echo",
        last_gitcode_managed_hash="gc-echo",
    )

    assert plan.desired_pairs == [(10, 20)]
    assert plan.known_pairs == [(10, 20)]
    assert [
        (item.github_issue, item.gitcode_issue, item.removed_by)
        for item in plan.tombstones
    ] == [(11, 21, "gitcode")]


def test_tombstone_not_cleared_while_opposite_stale() -> None:
    tombstone = IssueLinkTombstone(
        11, 21, "gitcode", "2026-07-22T09:00:00+00:00"
    )
    plan = _plan(
        known_pairs=[(11, 21)],
        tombstones=[tombstone],
        github=SideLinkObservation(native_github_issues=[11]),
    )

    assert plan.desired_pairs == []
    assert plan.tombstones == [tombstone]


def test_tombstone_clears_when_both_sides_clean() -> None:
    plan = _plan(
        known_pairs=[(11, 21)],
        tombstones=[IssueLinkTombstone(11, 21, "gitcode", NOW)],
    )

    assert plan.desired_pairs == []
    assert plan.tombstones == []


def test_removed_by_side_readd_revokes_tombstone() -> None:
    plan = _plan(
        known_pairs=[(11, 21)],
        tombstones=[IssueLinkTombstone(11, 21, "gitcode", NOW)],
        github=SideLinkObservation(native_github_issues=[11]),
        gitcode=SideLinkObservation(native_gitcode_issues=[21]),
    )

    assert plan.desired_pairs == [(11, 21)]
    assert plan.tombstones == []


def test_removed_by_side_readd_is_not_retombstoned_when_opposite_absent() -> None:
    plan = _plan(
        known_pairs=[(10, 20)],
        tombstones=[IssueLinkTombstone(10, 20, "github", NOW)],
        github=SideLinkObservation(native_github_issues=[10]),
    )

    assert plan.desired_pairs == [(10, 20)]
    assert plan.tombstones == []
    assert plan.clear_tombstone_keys == [(10, 20)]


def test_managed_and_legacy_presence_contribute_to_union() -> None:
    plan = _plan(
        github=SideLinkObservation(
            managed_issues=[11],
            legacy_github_issues=[10],
        ),
        gitcode=SideLinkObservation(legacy_gitcode_issues=[20]),
    )

    assert plan.desired_pairs == [(10, 20), (11, 21)]
    assert plan.pending == []


def test_managed_local_issue_maps_alongside_native() -> None:
    plan = _plan(
        github=SideLinkObservation(native_github_issues=[10]),
        gitcode=SideLinkObservation(managed_issues=[21]),
    )

    assert plan.desired_pairs == [(10, 20), (11, 21)]
    assert plan.pending == []


def test_pending_unmapped_and_cross_repo_are_not_desired() -> None:
    plan = _plan(
        github=SideLinkObservation(native_github_issues=[12, 99]),
        gitcode=SideLinkObservation(native_gitcode_issues=[22, 98]),
    )

    assert plan.desired_pairs == []
    assert [
        (item.side, item.issue, item.reason, item.first_seen_at, item.attempts)
        for item in plan.pending
    ] == [
        ("github", 12, "cross_repo_unsupported", NOW, 1),
        ("github", 99, "bot3_mapping_not_found", NOW, 1),
        ("gitcode", 22, "cross_repo_unsupported", NOW, 1),
        ("gitcode", 98, "bot3_mapping_not_found", NOW, 1),
    ]
