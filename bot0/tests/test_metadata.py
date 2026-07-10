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
