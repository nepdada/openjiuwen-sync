"""Helpers for mirroring GitHub PR closing issues onto GitCode MRs."""

from __future__ import annotations

from bot1_pr_mirror.issue_links import (
    build_gitcode_issue_link_set,
    parse_closing_issue_numbers_from_body,
    plan_issue_links,
)


def test_parse_closing_issue_numbers_from_body() -> None:
    body = "Please review.\n\nFixes #715\nCloses #10 and resolves #20.\nfixed #99"
    assert parse_closing_issue_numbers_from_body(body) == [715, 10, 20, 99]


def test_parse_closing_issue_numbers_ignores_non_keywords() -> None:
    body = "See issue #715 and PR #512 without a closing keyword."
    assert parse_closing_issue_numbers_from_body(body) == []


def test_resolve_desired_issue_pairs_drops_unlinked_github() -> None:
    from bot1_pr_mirror.issue_links import IssueLinkPlan, resolve_desired_issue_pairs

    plan = IssueLinkPlan(mapped=[(10, 20)], pending_github=[])
    pairs, gitcode = resolve_desired_issue_pairs(
        plan=plan,
        previous_pairs=[(10, 20), (11, 21)],
        github_closing=[10],
    )
    assert pairs == [(10, 20)]
    assert gitcode == [20]


def test_resolve_desired_issue_pairs_keeps_pending_previous() -> None:
    from bot1_pr_mirror.issue_links import IssueLinkPlan, resolve_desired_issue_pairs

    plan = IssueLinkPlan(mapped=[], pending_github=[11])
    pairs, gitcode = resolve_desired_issue_pairs(
        plan=plan,
        previous_pairs=[(11, 21)],
        github_closing=[11],
    )
    assert pairs == [(11, 21)]
    assert gitcode == [21]


def test_plan_issue_links_splits_mapped_and_pending() -> None:
    lookups = {
        715: ("openJiuwen/agent-core", 456),
        800: None,
    }
    plan = plan_issue_links(
        github_issue_numbers=[715, 800, 715],
        lookup=lambda n: lookups.get(n),
        preferred_gitcode_repo="openJiuwen/agent-core",
    )
    assert plan.mapped == [(715, 456)]
    assert plan.pending_github == [800]
    assert plan.gitcode_issue_numbers == [456]


def test_build_gitcode_issue_link_set_unions_and_keeps_sources() -> None:
    link_set = build_gitcode_issue_link_set(
        api_numbers=[20, 20, 0, "21", None],
        body_managed_numbers=[21, 19, -1, "19"],
    )
    assert link_set.api_numbers == [20, 21]
    assert link_set.body_managed_numbers == [21, 19]
    assert link_set.all_numbers == [20, 21, 19]
    assert link_set.api_only_numbers == [20]
    assert link_set.body_only_numbers == [19]


def test_build_gitcode_issue_link_set_empty() -> None:
    link_set = build_gitcode_issue_link_set()
    assert link_set.api_numbers == []
    assert link_set.body_managed_numbers == []
    assert link_set.all_numbers == []
