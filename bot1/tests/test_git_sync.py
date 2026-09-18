"""Tests for GitMirrorSync pull/N/head fetch handling."""

from __future__ import annotations

from pathlib import Path

import pytest

from bot1_pr_mirror.git_sync import GitMirrorSync, GitSyncError


@pytest.fixture
def syncer(tmp_path: Path) -> GitMirrorSync:
    return GitMirrorSync(
        workdir=tmp_path / "mirror",
        github_remote_url="https://github.com/org/repo.git",
        gitcode_remote_url="https://gitcode.com/org/repo.git",
    )


def test_fetch_pr_head_sha_uses_pull_ref(syncer: GitMirrorSync) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None, retry_push: bool = False) -> str:
        calls.append(args)
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return "abc123def4567890abcdef1234567890abcdef12\n"
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]

    sha = syncer.fetch_pr_head_sha(123, expected_sha="abc123def4567890abcdef1234567890abcdef12")

    assert sha == "abc123def4567890abcdef1234567890abcdef12"
    assert ["fetch", "github", "pull/123/head"] in calls


def test_push_pr_head_to_mirror_branch_pushes_fetch_head(syncer: GitMirrorSync) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None, retry_push: bool = False) -> str:
        calls.append(args)
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return "abc123def4567890abcdef1234567890abcdef12\n"
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]
    syncer._workdir.mkdir(parents=True)
    (syncer._workdir / ".git").mkdir()
    (syncer._workdir / ".git" / "shallow").write_text("abc123\n")

    syncer.push_pr_head_to_mirror_branch("github-pr-123-abc1234")

    assert ["fetch", "--unshallow", "github"] in calls
    assert ["push", "gitcode", "FETCH_HEAD:refs/heads/github-pr-123-abc1234"] in calls


def test_push_retries_transient_gitcode_errors(syncer: GitMirrorSync, monkeypatch) -> None:
    push_attempts = {"count": 0}
    sleeps: list[float] = []

    def fake_run_once(args: list[str], *, cwd: Path | None = None) -> str:
        if args[:2] == ["push", "gitcode"]:
            push_attempts["count"] += 1
            if push_attempts["count"] == 1:
                raise GitSyncError("git push failed: The requested URL returned error: 502")
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return "abc1234567890abcdef1234567890abcdef12\n"
        return ""

    monkeypatch.setattr(syncer, "_run_once", fake_run_once)
    monkeypatch.setattr("bot1_pr_mirror.git_sync.time.sleep", lambda seconds: sleeps.append(seconds))
    syncer._workdir.mkdir(parents=True)
    (syncer._workdir / ".git").mkdir()

    syncer.push_pr_head_to_mirror_branch("github-pr-27")

    assert push_attempts["count"] == 2
    assert sleeps == [5.0]


@pytest.mark.parametrize("rejection", ["(non-fast-forward)", "(fetch first)"])
def test_push_force_retries_when_remote_branch_diverged(
    syncer: GitMirrorSync,
    rejection: str,
) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None, retry_push: bool = False) -> str:
        calls.append(args)
        if args[:2] == ["push", "gitcode"]:
            raise GitSyncError(
                "git push gitcode FETCH_HEAD:refs/heads/github-pr-27 failed: "
                f"! [rejected] FETCH_HEAD -> github-pr-27 {rejection}"
            )
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return "abc1234567890abcdef1234567890abcdef12\n"
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]
    syncer._workdir.mkdir(parents=True)
    (syncer._workdir / ".git").mkdir()

    syncer.push_pr_head_to_mirror_branch("github-pr-27")

    spec = "FETCH_HEAD:refs/heads/github-pr-27"
    assert ["push", "gitcode", spec] in calls
    assert ["push", "--force", "gitcode", spec] in calls


def test_push_does_not_retry_permission_denied(syncer: GitMirrorSync, monkeypatch) -> None:
    attempts = {"count": 0}

    def fake_run_once(args: list[str], *, cwd: Path | None = None) -> str:
        attempts["count"] += 1
        raise GitSyncError("remote: not allowed to push to protected branch")

    monkeypatch.setattr(syncer, "_run_once", fake_run_once)
    syncer._workdir.mkdir(parents=True)
    (syncer._workdir / ".git").mkdir()

    with pytest.raises(GitSyncError):
        syncer.push_pr_head_to_mirror_branch("github-pr-27")

    assert attempts["count"] == 1


def test_sync_pr_head_to_mirror_fetches_then_pushes(syncer: GitMirrorSync) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], *, cwd: Path | None = None, retry_push: bool = False) -> str:
        calls.append(args)
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return "abc123def4567890abcdef1234567890abcdef12\n"
        return ""

    syncer._run = fake_run  # type: ignore[method-assign]

    sha = syncer.sync_pr_head_to_mirror(
        github_pr=456,
        branch="github-pr-456-abc1234",
        expected_sha="abc123def4567890abcdef1234567890abcdef12",
    )

    assert sha == "abc123def4567890abcdef1234567890abcdef12"
    assert ["fetch", "github", "pull/456/head"] in calls
    assert ["push", "gitcode", "FETCH_HEAD:refs/heads/github-pr-456-abc1234"] in calls
