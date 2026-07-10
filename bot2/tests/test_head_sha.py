from dataclasses import replace

from bot2_ci_writeback.metadata import resolve_mirror_metadata
from bot2_ci_writeback.metadata import MirrorMetadata


def test_resolve_mirror_metadata_prefers_pull_head_over_stale_body() -> None:
    meta = MirrorMetadata(
        github_pr=25,
        github_repo="openJiuwen-ai/test-sync",
        head_sha="321cffb2d7720d6d15ae2fa9206a313d3a798dca",
        base_branch="develop",
    )
    pull = {
        "head": {"ref": "github-pr-25", "sha": "81ec66d1234567890abcdef1234567890abcdef12"},
    }
    resolved = resolve_mirror_metadata(
        meta,
        pull=pull,
        bot1_last_head_sha="321cffb2d7720d6d15ae2fa9206a313d3a798dca",
        gitcode_pr_number=36,
    )
    assert resolved.head_sha == "81ec66d1234567890abcdef1234567890abcdef12"
    assert resolved is not meta


def test_resolve_mirror_metadata_uses_bot1_state_when_pull_head_missing() -> None:
    meta = MirrorMetadata(
        github_pr=25,
        github_repo="openJiuwen-ai/test-sync",
        head_sha="321cffb2d7720d6d15ae2fa9206a313d3a798dca",
        base_branch="develop",
    )
    resolved = resolve_mirror_metadata(
        meta,
        pull={},
        bot1_last_head_sha="81ec66d1234567890abcdef1234567890abcdef12",
        gitcode_pr_number=36,
    )
    assert resolved.head_sha == "81ec66d1234567890abcdef1234567890abcdef12"


def test_resolve_mirror_metadata_keeps_body_when_no_better_source() -> None:
    meta = MirrorMetadata(
        github_pr=25,
        github_repo="openJiuwen-ai/test-sync",
        head_sha="321cffb2d7720d6d15ae2fa9206a313d3a798dca",
        base_branch="develop",
    )
    resolved = resolve_mirror_metadata(meta, pull={}, gitcode_pr_number=36)
    assert resolved is meta


def test_resolve_mirror_metadata_prefers_branch_tip_over_bot1_state() -> None:
    meta = MirrorMetadata(
        github_pr=25,
        github_repo="openJiuwen-ai/test-sync",
        head_sha="321cffb2d7720d6d15ae2fa9206a313d3a798dca",
        base_branch="develop",
    )
    resolved = resolve_mirror_metadata(
        meta,
        pull={},
        bot1_last_head_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        branch_tip_sha="81ec66d1234567890abcdef1234567890abcdef12",
        gitcode_pr_number=36,
    )
    assert resolved.head_sha == "81ec66d1234567890abcdef1234567890abcdef12"


def test_resolve_mirror_metadata_uses_meta_comment_when_pull_head_missing() -> None:
    meta = MirrorMetadata(
        github_pr=25,
        github_repo="openJiuwen-ai/test-sync",
        head_sha="321cffb2d7720d6d15ae2fa9206a313d3a798dca",
        base_branch="develop",
    )
    resolved = resolve_mirror_metadata(
        meta,
        pull={},
        meta_comment_sha="81ec66d1234567890abcdef1234567890abcdef12",
        gitcode_pr_number=36,
    )
    assert resolved.head_sha == "81ec66d1234567890abcdef1234567890abcdef12"
