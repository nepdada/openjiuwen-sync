"""Tests for LFS guidance helpers."""

from __future__ import annotations

from bot1_pr_mirror.git_sync import GitSyncError
from bot1_pr_mirror.lfs_guidance import (
    LFS_GUIDANCE_MARKER,
    build_lfs_guidance_comment,
    is_lfs_objects_missing_error,
)


def test_is_lfs_objects_missing_error_detects_gitcode_message() -> None:
    exc = GitSyncError(
        "git push --force gitcode FETCH_HEAD:refs/heads/github-pr-152 failed: "
        "remote: GitCode: LFS objects are missing. Ensure LFS is properly set up "
        "or try a manual: git lfs push --all."
    )
    assert is_lfs_objects_missing_error(exc) is True
    assert is_lfs_objects_missing_error(GitSyncError("permission denied")) is False


def test_build_lfs_guidance_comment_is_bilingual_and_marked() -> None:
    body = build_lfs_guidance_comment("octocat")
    assert "@octocat" in body
    assert "Git LFS pointer files detected" in body
    assert "检测到 Git LFS 指针文件" in body
    assert "not supported" not in body.lower()
    assert "不支持" not in body
    assert "Bot1" not in body
    assert "GitCode" not in body
    assert "gitcode" not in body.lower()
    assert "mirror" not in body.lower()
    assert "镜像" not in body
    assert LFS_GUIDANCE_MARKER in body
