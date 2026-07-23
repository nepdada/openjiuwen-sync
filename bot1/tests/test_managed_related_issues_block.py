"""Tests for fenced Related Issues managed block helpers."""

from __future__ import annotations

from bot1_pr_mirror.issue_links import (
    MANAGED_BLOCK_END,
    MANAGED_BLOCK_START,
    list_legacy_bot1_github_issue_numbers,
    list_legacy_bot1_gitcode_issue_numbers,
    parse_gitcode_related_issue_numbers,
    parse_github_related_issue_numbers,
    related_issues_block_hash,
    remove_legacy_bot1_issue_link_lines,
    render_related_issues_block,
    upsert_related_issues_block,
)


def test_render_github_block_uses_fixes_only_local_numbers() -> None:
    block = render_related_issues_block(
        side="github",
        pairs=[(11, 21), (10, 20)],
        github_repo="acme/demo",
        gitcode_owner="gc",
        gitcode_repo="mirror",
    )
    assert "gitcode.com" not in block.lower()
    assert "GitCode" not in block
    assert "- Fixes #10" in block
    assert "- Fixes #11" in block
    assert parse_github_related_issue_numbers(block) == [10, 11]


def test_render_gitcode_block_uses_local_links_only() -> None:
    block = render_related_issues_block(
        side="gitcode",
        pairs=[(11, 21), (10, 20)],
        github_repo="acme/demo",
        gitcode_owner="gc",
        gitcode_repo="mirror",
    )
    assert "github.com" not in block.lower()
    assert "Fixes" not in block
    assert "GitHub" not in block
    assert "[#20](https://gitcode.com/gc/mirror/issues/20)" in block
    assert "[#21](https://gitcode.com/gc/mirror/issues/21)" in block
    assert parse_gitcode_related_issue_numbers(block) == [20, 21]


def test_upsert_preserves_author_blank_lines_outside_fence() -> None:
    body = "author note\n\n\n\nmore\n"
    block = render_related_issues_block(
        side="github",
        pairs=[(1, 2)],
        github_repo="acme/demo",
        gitcode_owner="gc",
        gitcode_repo="m",
    )
    out = upsert_related_issues_block(body, block)
    assert out.startswith("author note\n\n\n\nmore\n")
    assert MANAGED_BLOCK_START in out


def test_upsert_replace_preserves_trailing_body_bytes() -> None:
    block = render_related_issues_block(
        side="gitcode",
        pairs=[(1, 2)],
        github_repo="acme/demo",
        gitcode_owner="gc",
        gitcode_repo="m",
    )
    body = f"before\n\n{block}\n\nafter  \n\n\n"
    replacement = render_related_issues_block(
        side="gitcode",
        pairs=[(3, 4)],
        github_repo="acme/demo",
        gitcode_owner="gc",
        gitcode_repo="m",
    )
    out = upsert_related_issues_block(body, replacement)
    assert out.startswith("before\n\n")
    assert out.endswith("\n\nafter  \n\n\n")
    assert parse_gitcode_related_issue_numbers(out) == [4]


def test_upsert_replaces_fence_keeps_human_fixes() -> None:
    body = "Hello\n\nFixes #9\n"
    block = render_related_issues_block(
        side="github",
        pairs=[(1, 2)],
        github_repo="acme/demo",
        gitcode_owner="gc",
        gitcode_repo="m",
    )
    out = upsert_related_issues_block(body, block)
    assert "Fixes #9" in out
    assert MANAGED_BLOCK_START in out
    out2 = upsert_related_issues_block(
        out,
        render_related_issues_block(
            side="github",
            pairs=[],
            github_repo="acme/demo",
            gitcode_owner="gc",
            gitcode_repo="m",
        ),
    )
    assert "Fixes #9" in out2


def test_remove_legacy_keeps_bare_fixes() -> None:
    body = "Related issue: Fixes #3\n\nFixes #9\n"
    out = remove_legacy_bot1_issue_link_lines(body)
    assert "Related issue: Fixes #3" not in out
    assert "Fixes #9" in out


def test_remove_legacy_preserves_bare_gitcode_links() -> None:
    url = "https://gitcode.com/openJiuwen/test-sync/issues/20"
    body = (
        f"Related issue: [#20]({url})\n"
        f"[#20]({url})\n"
        f"{url}\n"
    )
    out = remove_legacy_bot1_issue_link_lines(
        body, gitcode_owner="openJiuwen", gitcode_repo="test-sync"
    )
    assert "Related issue: [#20]" not in out
    assert f"[#20]({url})" in out
    assert url in out


def test_hash_stable_for_normalized_block() -> None:
    a = render_related_issues_block(
        side="github",
        pairs=[(1, 2)],
        github_repo="a/b",
        gitcode_owner="g",
        gitcode_repo="c",
    )
    b = render_related_issues_block(
        side="github",
        pairs=[(1, 2)],
        github_repo="a/b",
        gitcode_owner="g",
        gitcode_repo="c",
    )
    assert related_issues_block_hash(a) == related_issues_block_hash(b)


def test_list_legacy_github_only_labeled_lines() -> None:
    body = "Related issue: Fixes #3\n\nFixes #9\n"
    assert list_legacy_bot1_github_issue_numbers(body) == [3]


def test_list_legacy_gitcode_only_labeled_related_issue() -> None:
    url5 = "https://gitcode.com/openJiuwen/test-sync/issues/5"
    url7 = "https://gitcode.com/openJiuwen/test-sync/issues/7"
    body = f"[#5]({url5})\nRelated issue: [#7]({url7})\n"
    assert list_legacy_bot1_gitcode_issue_numbers(
        body, owner="openJiuwen", repo="test-sync"
    ) == [7]


def test_parse_legacy_dual_platform_fence_github_side() -> None:
    legacy = (
        f"{MANAGED_BLOCK_START}\n"
        "Linked Closing Issues:\n"
        "- GitHub [#5](https://github.com/acme/demo/issues/5) <-> "
        "GitCode [#6](https://gitcode.com/gc/m/issues/6)\n"
        f"{MANAGED_BLOCK_END}\n"
    )
    assert parse_github_related_issue_numbers(legacy) == [5]
    assert parse_gitcode_related_issue_numbers(legacy) == [6]
