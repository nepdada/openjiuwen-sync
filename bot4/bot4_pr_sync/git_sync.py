"""Git branch sync from GitCode to GitHub fork for Bot4."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Optional

from shared.logging.console import log
from shared.retry import PUSH_RETRY_DELAYS, is_transient_git_sync_error
from shared.utils.sha import normalize_sha


class GitSyncError(RuntimeError):
    pass


class GitCodeToGitHubSync:
    def __init__(
        self,
        *,
        workdir: Path,
        github_remote_url: str,
        gitcode_remote_url: str,
        github_fork_remote_url: str | None = None,
    ) -> None:
        self._workdir = workdir
        self._github_url = github_remote_url
        self._gitcode_url = gitcode_remote_url
        self._github_fork_url = github_fork_remote_url

    def _run(self, args: list[str], *, cwd: Optional[Path] = None) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd or self._workdir,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            stderr = (result.stderr or result.stdout or "").strip()
            raise GitSyncError(f"git {' '.join(args)} failed: {stderr}")
        return (result.stdout or "").strip()

    def _run_with_push_retry(self, args: list[str], *, cwd: Optional[Path] = None) -> str:
        last_exc: GitSyncError | None = None
        for attempt, delay in enumerate(PUSH_RETRY_DELAYS, start=1):
            try:
                return self._run(args, cwd=cwd)
            except GitSyncError as exc:
                last_exc = exc
                if not is_transient_git_sync_error(str(exc)) or attempt >= len(PUSH_RETRY_DELAYS):
                    raise
                log(
                    "bot4",
                    f"git push transient error (attempt {attempt}/{len(PUSH_RETRY_DELAYS)}): {exc}; "
                    f"retry in {delay:.0f}s",
                )
                time.sleep(delay)
        assert last_exc is not None
        raise last_exc

    def _ensure_remote(self, name: str, url: str) -> None:
        result = subprocess.run(
            ["git", "remote"],
            cwd=self._workdir,
            capture_output=True,
            text=True,
            check=False,
        )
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

    def push_gitcode_ref_to_github_branch(
        self,
        *,
        fetch_spec: str,
        commit_sha: str,
        github_branch: str,
        force_push: bool = True,
        push_remote: str = "github-fork",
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
        self._run_with_push_retry(push_args)
        log(
            "bot4",
            f"pushed gitcode:{fetch_spec} ({normalized[:7]}) -> {push_remote}:{github_branch}",
        )
        return normalized
