"""Tests for exact branch synchronization between GitCode and GitHub."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from bot0_gitcode_sync.git_sync import GitCodeToGitHubSync, GitSyncTimeoutError


@pytest.fixture
def syncer(tmp_path: Path) -> GitCodeToGitHubSync:
    return GitCodeToGitHubSync(
        workdir=tmp_path / "repo",
        github_remote_url="https://github.com/org/repo.git",
        gitcode_remote_url="https://gitcode.com/org/repo.git",
        command_timeout_seconds=12.0,
    )


def test_sync_branch_fetches_gitcode_and_pushes_github(syncer: GitCodeToGitHubSync) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        calls.append(args)
        if args[:2] == ["rev-parse", "HEAD"]:
            return "abc123def4567890abcdef1234567890abcdef12\n"
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]

    sha = syncer.sync_branch("develop", force_push=True)

    assert sha == "abc123def4567890abcdef1234567890abcdef12"
    assert ["fetch", "gitcode", "develop"] in calls
    assert ["checkout", "-B", "develop"] in calls
    assert ["reset", "--hard", "gitcode/develop"] in calls
    assert ["push", "--force", "github", "develop"] in calls


def test_sync_branch_without_force_push(syncer: GitCodeToGitHubSync) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        calls.append(args)
        if args[:2] == ["rev-parse", "HEAD"]:
            return "abc123def4567890abcdef1234567890abcdef12\n"
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]
    syncer.sync_branch("master", force_push=False)
    assert ["push", "github", "master"] in calls


def test_sync_github_branch_to_gitcode_pushes_exact_sha(
    syncer: GitCodeToGitHubSync,
) -> None:
    calls: list[list[str]] = []
    github_sha = "abc123def4567890abcdef1234567890abcdef12"

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        calls.append(args)
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return f"{github_sha}\n"
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]

    sha = syncer.sync_github_branch_to_gitcode("master", force_push=True)

    assert sha == github_sha
    assert ["fetch", "github", "refs/heads/master"] in calls
    assert ["cat-file", "-e", f"{github_sha}^{{commit}}"] in calls
    assert [
        "push",
        "--force",
        "gitcode",
        f"{github_sha}:refs/heads/master",
    ] in calls
    assert not any("merge" in call for call in calls)


def test_sync_github_branch_to_gitcode_without_force(
    syncer: GitCodeToGitHubSync,
) -> None:
    calls: list[list[str]] = []
    github_sha = "abc123def4567890abcdef1234567890abcdef12"

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        calls.append(args)
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return github_sha
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]
    syncer.sync_github_branch_to_gitcode("develop", force_push=False)

    assert [
        "push",
        "gitcode",
        f"{github_sha}:refs/heads/develop",
    ] in calls


def test_sync_github_source_branch_to_different_gitcode_target(
    syncer: GitCodeToGitHubSync,
) -> None:
    calls: list[list[str]] = []
    github_sha = "abc123def4567890abcdef1234567890abcdef12"

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        calls.append(args)
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return github_sha
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]
    syncer.sync_github_branch_to_gitcode(
        "main",
        target_branch="master",
        force_push=True,
    )

    assert ["fetch", "github", "refs/heads/main"] in calls
    assert [
        "push",
        "--force",
        "gitcode",
        f"{github_sha}:refs/heads/master",
    ] in calls


def test_push_gitcode_ref_to_github_branch(syncer: GitCodeToGitHubSync) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        calls.append(args)
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]
    sha = syncer.push_gitcode_ref_to_github_branch(
        fetch_spec="feature/foo",
        commit_sha="abc123def4567890abcdef1234567890abcdef12",
        github_branch="gitcode-mr-123-abc123d",
        force_push=True,
    )
    assert sha == "abc123def4567890abcdef1234567890abcdef12"
    assert ["fetch", "gitcode", "feature/foo"] in calls
    assert [
        "push",
        "--force",
        "github",
        "abc123def4567890abcdef1234567890abcdef12:refs/heads/gitcode-mr-123-abc123d",
    ] in calls


def test_push_gitcode_ref_to_github_fork_branch(tmp_path: Path) -> None:
    syncer = GitCodeToGitHubSync(
        workdir=tmp_path / "repo",
        github_remote_url="https://github.com/org/upstream.git",
        gitcode_remote_url="https://gitcode.com/org/repo.git",
        github_fork_remote_url="https://github.com/org/fork.git",
    )
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        calls.append(args)
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]
    syncer.push_gitcode_ref_to_github_branch(
        fetch_spec="feature/foo",
        commit_sha="abc123def4567890abcdef1234567890abcdef12",
        github_branch="gitcode-mr-123-abc123d",
        force_push=True,
        push_remote="github-fork",
    )
    assert [
        "push",
        "--force",
        "github-fork",
        "abc123def4567890abcdef1234567890abcdef12:refs/heads/gitcode-mr-123-abc123d",
    ] in calls


def test_run_passes_timeout_to_subprocess(syncer: GitCodeToGitHubSync) -> None:
    syncer._workdir.mkdir(parents=True, exist_ok=True)

    with patch("bot0_gitcode_sync.git_sync.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "status"],
            returncode=0,
            stdout="",
            stderr="",
        )
        syncer._run(["status"])
        assert mock_run.call_args.kwargs["timeout"] == 12.0


def test_run_timeout_raises_git_sync_error(syncer: GitCodeToGitHubSync) -> None:
    syncer._workdir.mkdir(parents=True, exist_ok=True)

    with patch(
        "bot0_gitcode_sync.git_sync.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd=["git", "fetch"], timeout=12.0),
    ), pytest.raises(GitSyncTimeoutError, match="timed out after 12"):
        syncer._run(["fetch", "gitcode", "main"])
