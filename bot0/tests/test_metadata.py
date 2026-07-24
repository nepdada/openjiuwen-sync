"""Tests for GitHub mirror metadata parsing."""

from __future__ import annotations

from bot0_gitcode_sync.metadata import parse_github_mirror_ref


def test_parse_bot1_mirror_block() -> None:
    body = "\n".join(
        [
            "<!-- bot1-mirror-meta -->",
            "github_pr: 99",
            "github_repo: org/repo",
            "head_sha: abc123",
            "base_branch: develop",
            "<!-- /bot1-mirror-meta -->",
        ]
    )
    ref = parse_github_mirror_ref(body)
    assert ref is not None
    assert ref.github_pr == 99
    assert ref.github_repo == "org/repo"


def test_parse_loose_fields() -> None:
    body = "github_pr: 7\ngithub_repo: foo/bar\n"
    ref = parse_github_mirror_ref(body)
    assert ref is not None
    assert ref.github_pr == 7


def test_returns_none_for_native_pr() -> None:
    assert parse_github_mirror_ref("Regular GitCode PR description") is None


def test_parse_bot4_pr_sync_meta() -> None:
    body = "\n".join(
        [
            "Original GitCode PR body",
            "",
            "<!-- bot4-pr-sync-meta",
            "schema_version: 1",
            "source: gitcode",
            "gitcode_repo: openJiuwen/test-sync",
            "gitcode_mr: 123",
            "github_repo: openJiuwen-ai/test-sync",
            "github_pr: 456",
            "github_branch: sync/pr-123",
            "-->",
        ]
    )
    ref = parse_github_mirror_ref(body)
    assert ref is not None
    assert ref.github_pr == 456
    assert ref.github_repo == "openJiuwen-ai/test-sync"
    assert ref.github_branch == "sync/pr-123"
    assert ref.is_bot4 is True


def test_parse_bot1_mirror_is_not_bot4() -> None:
    body = "\n".join(
        [
            "<!-- bot1-mirror-meta -->",
            "github_pr: 99",
            "github_repo: org/repo",
            "<!-- /bot1-mirror-meta -->",
        ]
    )
    ref = parse_github_mirror_ref(body)
    assert ref is not None
    assert ref.is_bot4 is False
