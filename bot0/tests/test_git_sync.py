"""Tests for GitCode → GitHub branch sync."""

from __future__ import annotations

from pathlib import Path

import pytest

from bot0_gitcode_sync.git_sync import GitCodeToGitHubSync


@pytest.fixture
def syncer(tmp_path: Path) -> GitCodeToGitHubSync:
    return GitCodeToGitHubSync(
        workdir=tmp_path / "repo",
        github_remote_url="https://github.com/org/repo.git",
        gitcode_remote_url="https://gitcode.com/org/repo.git",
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
    assert ["push", "--force", "github", "abc123def4567890abcdef1234567890abcdef12:refs/heads/gitcode-mr-123-abc123d"] in calls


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
