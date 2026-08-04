"""GitCode → GitHub sync helpers with subprocess mocked."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from bot4_pr_sync.git_sync import GitCodeToGitHubSync, GitSyncError


@pytest.fixture
def syncer(tmp_path: Path) -> GitCodeToGitHubSync:
    return GitCodeToGitHubSync(
        workdir=tmp_path / "repo",
        github_remote_url="https://github.com/org/repo.git",
        gitcode_remote_url="https://gitcode.com/org/repo.git",
        github_fork_remote_url="https://github.com/org/fork.git",
    )


def test_run_raises_on_nonzero(syncer: GitCodeToGitHubSync) -> None:
    syncer._workdir.mkdir(parents=True, exist_ok=True)
    with patch("bot4_pr_sync.git_sync.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "status"],
            returncode=1,
            stdout="",
            stderr="boom",
        )
        with pytest.raises(GitSyncError, match="boom"):
            syncer._run(["status"])


def test_ensure_repo_init_and_existing(syncer: GitCodeToGitHubSync) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        calls.append(args)
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]
    syncer.ensure_repo()
    assert ["init"] in calls
    assert ["remote", "add", "github", syncer._github_url] in calls
    assert ["remote", "add", "gitcode", syncer._gitcode_url] in calls
    assert ["remote", "add", "github-fork", syncer._github_fork_url] in calls

    (syncer._workdir / ".git").mkdir(parents=True, exist_ok=True)
    calls.clear()

    with patch.object(syncer, "_ensure_remote") as ensure_remote:
        syncer._run = fake_run  # type: ignore[method-assign]
        syncer.ensure_repo()
        assert ["remote", "set-url", "github", syncer._github_url] in calls
        assert ["remote", "set-url", "gitcode", syncer._gitcode_url] in calls
        ensure_remote.assert_called_once_with("github-fork", syncer._github_fork_url)


def test_ensure_remote_add_and_set_url(syncer: GitCodeToGitHubSync) -> None:
    syncer._workdir.mkdir(parents=True, exist_ok=True)
    run_calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        run_calls.append(args)
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]

    with patch("bot4_pr_sync.git_sync.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "remote"],
            returncode=0,
            stdout="github\ngitcode\n",
            stderr="",
        )
        syncer._ensure_remote("github-fork", "https://example/fork.git")
        assert ["remote", "add", "github-fork", "https://example/fork.git"] in run_calls

    run_calls.clear()
    with patch("bot4_pr_sync.git_sync.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=["git", "remote"],
            returncode=0,
            stdout="github\ngitcode\ngithub-fork\n",
            stderr="",
        )
        syncer._ensure_remote("github-fork", "https://example/fork2.git")
        assert [
            "remote",
            "set-url",
            "github-fork",
            "https://example/fork2.git",
        ] in run_calls


def test_ensure_not_shallow_and_push(syncer: GitCodeToGitHubSync) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None) -> str:
        calls.append(args)
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]
    syncer.ensure_repo = lambda: None  # type: ignore[method-assign]
    syncer._workdir.mkdir(parents=True, exist_ok=True)
    (syncer._workdir / ".git").mkdir(parents=True, exist_ok=True)
    (syncer._workdir / ".git" / "shallow").write_text("", encoding="utf-8")

    sha = syncer.push_gitcode_ref_to_github_branch(
        fetch_spec="feature/x",
        commit_sha="abc123def4567890abcdef1234567890abcdef12",
        github_branch="sync/pr-1",
        force_push=True,
    )
    assert sha == "abc123def4567890abcdef1234567890abcdef12"
    assert ["fetch", "--unshallow", "gitcode"] in calls
    assert ["fetch", "gitcode", "feature/x"] in calls
    assert [
        "push",
        "--force",
        "github-fork",
        "abc123def4567890abcdef1234567890abcdef12:refs/heads/sync/pr-1",
    ] in calls

    calls.clear()
    (syncer._workdir / ".git" / "shallow").unlink()
    syncer.push_gitcode_ref_to_github_branch(
        fetch_spec="feature/x",
        commit_sha="abc123def4567890abcdef1234567890abcdef12",
        github_branch="sync/pr-1",
        force_push=False,
        push_remote="github",
    )
    assert ["fetch", "--unshallow", "gitcode"] not in calls
    assert [
        "push",
        "github",
        "abc123def4567890abcdef1234567890abcdef12:refs/heads/sync/pr-1",
    ] in calls
