"""Unit tests for release body issue/PR link rewrite (bot2-style mappings)."""

from __future__ import annotations

from shared.cross_platform_links import MappedGithubIssue, MappedGithubPr

from bot5_release_sync.sync_releases import rewrite_release_body


def test_rewrite_release_body_maps_issue_md_without_hash_in_label() -> None:
    body = "[25](https://gitcode.com/openJiuwen/test-sync/issues/25)"

    def lookup(repo: str, number: int) -> MappedGithubIssue | None:
        if repo == "openJiuwen/test-sync" and number == 25:
            return MappedGithubIssue(
                github_repo="openJiuwen-ai/test-sync",
                github_issue_number=82,
            )
        return None

    out = rewrite_release_body(
        body,
        gc_user="openJiuwen",
        gc_repo="test-sync",
        gh_user="openJiuwen-ai",
        gh_repo="test-sync",
        issue_lookup=lookup,
    )
    assert out == "#82"


def test_rewrite_release_body_keeps_unmapped_issue() -> None:
    body = "See [#1206](https://gitcode.com/openJiuwen/jiuwenswarm/issues/1206)"
    out = rewrite_release_body(
        body,
        gc_user="openJiuwen",
        gc_repo="jiuwenswarm",
        gh_user="openJiuwen-ai",
        gh_repo="jiuwenswarm",
        issue_lookup=lambda _r, _n: None,
    )
    assert "gitcode.com/openJiuwen/jiuwenswarm/issues/1206" in out


def test_rewrite_release_body_maps_gitcode_pr_via_lookup() -> None:
    body = "Shipped in https://gitcode.com/openJiuwen/jiuwenswarm/pulls/99"

    def pr_lookup(repo: str, number: int) -> MappedGithubPr | None:
        if repo == "openJiuwen/jiuwenswarm" and number == 99:
            return MappedGithubPr(github_repo="openJiuwen-ai/jiuwenswarm", github_pr=7)
        return None

    out = rewrite_release_body(
        body,
        gc_user="openJiuwen",
        gc_repo="jiuwenswarm",
        gh_user="openJiuwen-ai",
        gh_repo="jiuwenswarm",
        pr_lookup=pr_lookup,
    )
    assert out == "Shipped in #7"
    assert "gitcode.com" not in out


def test_rewrite_release_body_maps_bare_issue_url() -> None:
    body = "See https://gitcode.com/openJiuwen/jiuwenswarm/issues/1206"

    def lookup(repo: str, number: int) -> MappedGithubIssue | None:
        if repo == "openJiuwen/jiuwenswarm" and number == 1206:
            return MappedGithubIssue(
                github_repo="openJiuwen-ai/jiuwenswarm",
                github_issue_number=42,
            )
        return None

    out = rewrite_release_body(
        body,
        gc_user="openJiuwen",
        gc_repo="jiuwenswarm",
        gh_user="openJiuwen-ai",
        gh_repo="jiuwenswarm",
        issue_lookup=lookup,
    )
    assert out == "See #42"


def test_rewrite_release_body_still_rewrites_tree_links() -> None:
    body = "See https://gitcode.com/gc-org/repo/tree/main/README.md"
    out = rewrite_release_body(
        body, gc_user="gc-org", gc_repo="repo", gh_user="gh-org", gh_repo="repo"
    )
    assert out == "See https://github.com/gh-org/repo/tree/main/README.md"


def test_rewrite_release_body_keeps_gitcode_pull_singular_for_mapping() -> None:
    """``/pull/N`` must stay on GitCode until PR lookup runs (not become github /pull/N)."""
    body = "See https://gitcode.com/openJiuwen/jiuwenswarm/pull/99"

    def pr_lookup(repo: str, number: int) -> MappedGithubPr | None:
        if repo == "openJiuwen/jiuwenswarm" and number == 99:
            return MappedGithubPr(github_repo="openJiuwen-ai/jiuwenswarm", github_pr=7)
        return None

    out = rewrite_release_body(
        body,
        gc_user="openJiuwen",
        gc_repo="jiuwenswarm",
        gh_user="openJiuwen-ai",
        gh_repo="jiuwenswarm",
        pr_lookup=pr_lookup,
    )
    assert out == "See #7"


def test_rewrite_release_body_keeps_unmapped_pull_singular_on_gitcode() -> None:
    body = "See https://gitcode.com/openJiuwen/jiuwenswarm/pull/99"
    out = rewrite_release_body(
        body,
        gc_user="openJiuwen",
        gc_repo="jiuwenswarm",
        gh_user="openJiuwen-ai",
        gh_repo="jiuwenswarm",
        pr_lookup=lambda _r, _n: None,
    )
    assert "gitcode.com/openJiuwen/jiuwenswarm/pull/99" in out
    assert "github.com" not in out


def test_rewrite_release_body_neutralizes_bare_hash_without_lookup() -> None:
    body = "Step #9 is optional."
    out = rewrite_release_body(
        body, gc_user="gc-org", gc_repo="repo", gh_user="gh-org", gh_repo="repo"
    )
    assert "#\u200b9" in out
    assert "Step #" in out
