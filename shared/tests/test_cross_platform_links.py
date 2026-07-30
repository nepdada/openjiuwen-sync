"""Tests for shared cross-platform issue/PR body rewrite helpers."""

from __future__ import annotations

from shared.cross_platform_links import (
    MappedGithubIssue,
    MappedGithubPr,
    prepare_gitcode_to_github_body,
    prepare_github_to_gitcode_body,
    rewrite_gitcode_issue_links,
    rewrite_github_issue_refs,
)
from shared.cross_platform_links.models import MappedGitcodeIssue


def test_prepare_gitcode_to_github_neutralizes_then_rewrites() -> None:
    def lookup(repo: str, number: int) -> MappedGithubIssue | None:
        if repo == "openJiuwen/test-sync" and number == 18:
            return MappedGithubIssue(
                github_repo="openJiuwen-ai/test-sync",
                github_issue_number=42,
            )
        return None

    body = (
        "See [#18](https://gitcode.com/openJiuwen/test-sync/issues/18) "
        "and also #9 for context."
    )
    out = prepare_gitcode_to_github_body(
        body,
        github_repo="openJiuwen-ai/test-sync",
        lookup=lookup,
    )
    assert "#42" in out
    assert "#\u200b9" in out
    assert "[#18]" not in out


def test_prepare_github_to_gitcode_rewrites_mapped_hash() -> None:
    def lookup(repo: str, number: int) -> MappedGitcodeIssue | None:
        if repo == "openJiuwen-ai/test-sync" and number == 42:
            return MappedGitcodeIssue(
                gitcode_repo="openJiuwen/test-sync",
                gitcode_issue_number=18,
            )
        return None

    out = prepare_github_to_gitcode_body(
        "Fixes #42",
        github_repo="openJiuwen-ai/test-sync",
        lookup=lookup,
    )
    assert out == "Fixes [#18](https://gitcode.com/openJiuwen/test-sync/issues/18)"


def test_rewrite_gitcode_pr_link_via_lookup() -> None:
    def pr_lookup(repo: str, number: int) -> MappedGithubPr | None:
        if repo == "openJiuwen/test-sync" and number == 70:
            return MappedGithubPr(github_repo="openJiuwen-ai/test-sync", github_pr=9)
        return None

    body = "[!70](https://gitcode.com/openJiuwen/test-sync/merge_requests/70)"
    out = rewrite_gitcode_issue_links(
        body,
        github_repo="openJiuwen-ai/test-sync",
        lookup=None,
        pr_lookup=pr_lookup,
    )
    assert out == "#9"


def test_rewrite_gitcode_bare_issue_url_via_lookup() -> None:
    def lookup(repo: str, number: int) -> MappedGithubIssue | None:
        if repo == "openJiuwen/test-sync" and number == 18:
            return MappedGithubIssue(
                github_repo="openJiuwen-ai/test-sync",
                github_issue_number=42,
            )
        return None

    body = "See https://gitcode.com/openJiuwen/test-sync/issues/18 please"
    out = rewrite_gitcode_issue_links(
        body,
        github_repo="openJiuwen-ai/test-sync",
        lookup=lookup,
    )
    assert out == "See #42 please"


def test_rewrite_gitcode_issue_md_without_hash_in_label() -> None:
    """GitCode UI often writes ``[25](…/issues/25)`` without ``#`` in the label."""

    def lookup(repo: str, number: int) -> MappedGithubIssue | None:
        if repo == "openJiuwen/test-sync" and number == 25:
            return MappedGithubIssue(
                github_repo="openJiuwen-ai/test-sync",
                github_issue_number=82,
            )
        return None

    body = "[25](https://gitcode.com/openJiuwen/test-sync/issues/25)"
    out = rewrite_gitcode_issue_links(
        body,
        github_repo="openJiuwen-ai/test-sync",
        lookup=lookup,
    )
    assert out == "#82"


def test_rewrite_gitcode_bare_issue_url_skips_markdown_inner_url() -> None:
    """Unmapped markdown links must not become ``[#18](#42)`` via bare-URL pass."""

    def lookup(repo: str, number: int) -> MappedGithubIssue | None:
        if repo == "openJiuwen/test-sync" and number == 18:
            return MappedGithubIssue(
                github_repo="openJiuwen-ai/test-sync",
                github_issue_number=42,
            )
        return None

    # Mapped markdown is fully replaced in the markdown pass.
    body = "[#18](https://gitcode.com/openJiuwen/test-sync/issues/18)"
    out = rewrite_gitcode_issue_links(
        body,
        github_repo="openJiuwen-ai/test-sync",
        lookup=lookup,
    )
    assert out == "#42"


def test_rewrite_github_keeps_unmapped() -> None:
    assert (
        rewrite_github_issue_refs(
            "see #99",
            github_repo="openJiuwen-ai/test-sync",
            lookup=lambda *_: None,
        )
        == "see #99"
    )
