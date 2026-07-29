"""Git branch sync from GitCode to GitHub."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

from shared.logging.console import log
from shared.utils.sha import normalize_sha


class GitSyncError(RuntimeError):
    pass


class GitSyncTimeoutError(GitSyncError):
    """Raised when a git subprocess exceeds ``command_timeout_seconds``."""


class GitCodeToGitHubSync:
    def __init__(
        self,
        *,
        workdir: Path,
        github_remote_url: str,
        gitcode_remote_url: str,
        github_fork_remote_url: str | None = None,
        command_timeout_seconds: float = 600.0,
    ) -> None:
        self._workdir = workdir
        self._github_url = github_remote_url
        self._gitcode_url = gitcode_remote_url
        self._github_fork_url = github_fork_remote_url
        self._command_timeout_seconds = float(command_timeout_seconds)

    def _run(self, args: list[str], *, cwd: Optional[Path] = None) -> str:
        timeout = self._command_timeout_seconds if self._command_timeout_seconds > 0 else None
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=cwd or self._workdir,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitSyncTimeoutError(
                f"git {' '.join(args)} timed out after {self._command_timeout_seconds}s"
            ) from exc
        if result.returncode != 0:
            stderr = (result.stderr or result.stdout or "").strip()
            raise GitSyncError(f"git {' '.join(args)} failed: {stderr}")
        return (result.stdout or "").strip()

    def _ensure_remote(self, name: str, url: str) -> None:
        timeout = self._command_timeout_seconds if self._command_timeout_seconds > 0 else None
        try:
            result = subprocess.run(
                ["git", "remote"],
                cwd=self._workdir,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitSyncTimeoutError(
                f"git remote timed out after {self._command_timeout_seconds}s"
            ) from exc
        remotes = {line.strip() for line in (result.stdout or "").splitlines() if line.strip()}
        if name in remotes:
            self._run(["remote", "set-url", name, url])
        else:
            self._run(["remote", "add", name, url])

    def ensure_repo(self) -> None:
        self._workdir.mkdir(parents=True, exist_ok=True)
        if not (self._workdir / ".git").exists():
            self._run(["init"], cwd=self._workdir)
            self._run(["remote", "add", "github", self._github_url])
            self._run(["remote", "add", "gitcode", self._gitcode_url])
            if self._github_fork_url:
                self._run(["remote", "add", "github-fork", self._github_fork_url])
        else:
            self._run(["remote", "set-url", "github", self._github_url])
            self._run(["remote", "set-url", "gitcode", self._gitcode_url])
            if self._github_fork_url:
                self._ensure_remote("github-fork", self._github_fork_url)

    def _is_shallow(self) -> bool:
        return (self._workdir / ".git" / "shallow").exists()

    def _ensure_not_shallow(self) -> None:
        if self._is_shallow():
            self._run(["fetch", "--unshallow", "gitcode"])

    def sync_branch(self, branch: str, *, force_push: bool) -> str:
        """Fetch ``branch`` from GitCode and push it to GitHub."""
        self.ensure_repo()
        self._ensure_not_shallow()
        self._run(["fetch", "gitcode", branch])
        self._run(["checkout", "-B", branch])
        self._run(["reset", "--hard", f"gitcode/{branch}"])
        push_args = ["push", "github", branch]
        if force_push:
            push_args.insert(1, "--force")
        self._run(push_args)
        sha = normalize_sha(self._run(["rev-parse", "HEAD"]))
        log("bot0", f"synced gitcode:{branch} -> github:{branch} ({sha[:7]})")
        return sha

    def push_gitcode_ref_to_github_branch(
        self,
        *,
        fetch_spec: str,
        commit_sha: str,
        github_branch: str,
        force_push: bool = True,
        push_remote: str = "github",
    ) -> str:
        """Fetch a GitCode ref and push its tip commit to a GitHub branch."""
        self.ensure_repo()
        self._ensure_not_shallow()
        self._run(["fetch", "gitcode", fetch_spec])
        normalized = normalize_sha(commit_sha)
        self._run(["cat-file", "-e", f"{normalized}^{{commit}}"])
        push_args = ["push", push_remote, f"{normalized}:refs/heads/{github_branch}"]
        if force_push:
            push_args.insert(1, "--force")
        self._run(push_args)
        log(
            "bot0",
            f"pushed gitcode:{fetch_spec} ({normalized[:7]}) -> {push_remote}:{github_branch}",
        )
        return normalized
