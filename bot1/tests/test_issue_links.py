"""Helpers for mirroring GitHub PR closing issues onto GitCode MRs."""

from __future__ import annotations

from bot1_pr_mirror.issue_links import (
    ReverseIssueLinkPlan,
    append_gitcode_issue_links,
    append_github_closing_issue_links,
    body_has_gitcode_issue_reference,
    body_has_github_closing_issue_reference,
    build_gitcode_issue_link_set,
    gitcode_issue_markdown_link,
    github_closing_issue_link,
    list_managed_github_closing_issue_numbers,
    parse_closing_issue_numbers_from_body,
    plan_issue_links,
    plan_reverse_issue_links,
    remove_github_closing_issue_links,
    resolve_desired_reverse_issue_pairs,
)


def test_parse_closing_issue_numbers_from_body() -> None:
    body = "Please review.\n\nFixes #715\nCloses #10 and resolves #20.\nfixed #99"
    assert parse_closing_issue_numbers_from_body(body) == [715, 10, 20, 99]


def test_parse_closing_issue_numbers_ignores_non_keywords() -> None:
    body = "See issue #715 and PR #512 without a closing keyword."
    assert parse_closing_issue_numbers_from_body(body) == []


def test_append_gitcode_issue_links_uses_labeled_markdown_url() -> None:
    body = "Hello"
    updated = append_gitcode_issue_links(body, [20, 20, 21], owner="openJiuwen", repo="test-sync")
    assert (
        "Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)"
        in updated
    )
    assert (
        "Related issue: [#21](https://gitcode.com/openJiuwen/test-sync/issues/21)"
        in updated
    )
    assert updated.count("Related issue: [#20]") == 1
    assert body_has_gitcode_issue_reference(
        updated, 20, owner="openJiuwen", repo="test-sync"
    )


def test_append_gitcode_issue_links_dedupes_existing_url() -> None:
    existing = gitcode_issue_markdown_link("openJiuwen", "test-sync", 20)
    body = f"Hello\n\n{existing}\n"
    updated = append_gitcode_issue_links(
        body, [20, 21], owner="openJiuwen", repo="test-sync"
    )
    assert updated.count("issues/20") == 1
    assert (
        "Related issue: [#21](https://gitcode.com/openJiuwen/test-sync/issues/21)"
        in updated
    )


def test_gitcode_issue_markdown_link_labels_related_issue() -> None:
    assert gitcode_issue_markdown_link("openJiuwen", "test-sync", 20) == (
        "Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)"
    )


def test_remove_gitcode_issue_links_strips_related_and_legacy() -> None:
    from bot1_pr_mirror.issue_links import remove_gitcode_issue_links

    body = (
        "meta\n\n"
        "Related issue: [#20](https://gitcode.com/openJiuwen/test-sync/issues/20)\n"
        "Related issue: [#19](https://gitcode.com/openJiuwen/test-sync/issues/19)\n"
        "Fixes #18\n"
        "[#17](https://gitcode.com/openJiuwen/test-sync/issues/17)\n"
    )
    updated = remove_gitcode_issue_links(
        body, [20, 18, 17], owner="openJiuwen", repo="test-sync"
    )
    assert "issues/20" not in updated
    assert "Fixes #18" not in updated
    assert "issues/17" not in updated
    assert "Related issue: [#19]" in updated
    assert "meta" in updated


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


def test_plan_issue_links_ignores_reverse_echo_github_numbers() -> None:
    lookups = {
        715: ("openJiuwen/agent-core", 456),
        716: ("openJiuwen/agent-core", 457),
    }
    plan = plan_issue_links(
        github_issue_numbers=[715, 716],
        lookup=lambda n: lookups.get(n),
        preferred_gitcode_repo="openJiuwen/agent-core",
        ignore_github_numbers=[715],
    )
    assert plan.mapped == [(716, 457)]
    assert plan.ignored_github == [715]
    assert plan.pending_github == []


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


def test_github_closing_issue_link_uses_fixes_keyword() -> None:
    assert github_closing_issue_link(715) == "Related issue: Fixes #715"


def test_append_github_closing_issue_links_skips_existing_keyword() -> None:
    body = "Please review.\n\nCloses #10\n"
    updated = append_github_closing_issue_links(body, [10, 20])
    assert "Related issue: Fixes #20" in updated
    assert updated.count("#10") == 1
    assert "Related issue: Fixes #10" not in updated


def test_remove_github_closing_issue_links_keeps_human_bare_fixes() -> None:
    body = (
        "meta\n\n"
        "Related issue: Fixes #20\n"
        "Related issue: Fixes #19\n"
        "Fixes #18\n"
    )
    updated = remove_github_closing_issue_links(body, [20, 18])
    assert "Related issue: Fixes #20" not in updated
    assert "Related issue: Fixes #19" in updated
    # Bare human / legacy line is not bot-managed; leave it alone.
    assert "Fixes #18" in updated


def test_list_managed_github_closing_issue_numbers() -> None:
    body = (
        "Related issue: Fixes #20\n"
        "Fixes #18\n"
        "Related issue: Fixes #19\n"
    )
    assert list_managed_github_closing_issue_numbers(body) == [20, 19]
    assert body_has_github_closing_issue_reference(body, 18)


def test_plan_reverse_issue_links_maps_pending_and_ignores_echo() -> None:
    link_set = build_gitcode_issue_link_set(
        api_numbers=[20, 21],
        body_managed_numbers=[20, 22],  # 22 is forward-sync echo only in body
    )
    lookups = {
        20: ("openJiuwen-ai/test-sync", 715),
        21: None,
        22: ("openJiuwen-ai/test-sync", 800),
    }
    plan = plan_reverse_issue_links(
        link_set=link_set,
        lookup=lambda n: lookups.get(n),
        preferred_github_repo="openJiuwen-ai/test-sync",
        ignore_gitcode_numbers=[22],  # Bot1 wrote this on GitCode → do not echo
    )
    assert plan.mapped == [(715, 20)]
    assert plan.pending_gitcode == [21]
    assert plan.ignored_gitcode == [22]
    assert plan.github_issue_numbers == [715]


def test_plan_reverse_issue_links_pending_wrong_github_repo() -> None:
    link_set = build_gitcode_issue_link_set(api_numbers=[20])
    plan = plan_reverse_issue_links(
        link_set=link_set,
        lookup=lambda _n: ("other-org/other-repo", 715),
        preferred_github_repo="openJiuwen-ai/test-sync",
    )
    assert plan.mapped == []
    assert plan.pending_gitcode == [20]


def test_resolve_desired_reverse_issue_pairs_drops_unlinked_gitcode() -> None:
    plan = ReverseIssueLinkPlan(mapped=[(10, 20)], pending_gitcode=[], ignored_gitcode=[])
    pairs, github = resolve_desired_reverse_issue_pairs(
        plan=plan,
        previous_pairs=[(10, 20), (11, 21)],
        gitcode_linked=[20],
    )
    assert pairs == [(10, 20)]
    assert github == [10]


def test_resolve_desired_reverse_issue_pairs_keeps_pending_previous() -> None:
    plan = ReverseIssueLinkPlan(mapped=[], pending_gitcode=[21], ignored_gitcode=[])
    pairs, github = resolve_desired_reverse_issue_pairs(
        plan=plan,
        previous_pairs=[(11, 21)],
        gitcode_linked=[21],
    )
    assert pairs == [(11, 21)]
    assert github == [11]
